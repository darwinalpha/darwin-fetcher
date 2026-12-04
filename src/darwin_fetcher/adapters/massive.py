"""Massive (formerly Polygon.io) REST adapter.

No SDK is required: the adapter uses ``urllib`` from the standard library and
returns the raw ``results`` array as a DataFrame. Field-name normalization and
timestamp conversion belong to the clean layer.

Credentials are supplied by the caller via ``ensure_ready(credentials)``. The
library never reads ``MASSIVE_API_KEY`` or any other environment variable.

Supported methods:

* ``tickers`` (alias ``reference_tickers``) — ``GET /v3/reference/tickers``.
  Defaults to ``market=stocks``, ``active=true``, ``limit=1000``. ``type`` can
  select ``CS`` / ``ETF`` / ``ADRC``; ``next_url`` / ``cursor`` page forward.
* ``grouped`` (aliases ``grouped_daily``, ``daily``) —
  ``GET /v2/aggs/grouped/locale/us/market/stocks/{date}``. One call returns the
  whole US market for that date. ``adjusted`` defaults to ``false`` (raw OHLCV).
* ``aggs`` (aliases ``aggregates``, ``daily_aggs``) —
  ``GET /v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from}/{to}``.
  ``adjusted`` defaults to ``false``. ``start_date`` / ``end_date`` and
  ``since_ts_millis`` / ``until_ts_millis`` map to ``from`` / ``to``.

Every response carries pagination metadata in ``DataFrame.attrs``:
``next_url``, ``count`` and ``request_id``. Pass ``next_url`` (or a bare
``cursor``) back as a collect parameter to fetch the next page. Rate limiting
is the caller's responsibility via ``Policies(rate_limit=...)``; the free tier
allows 5 requests/minute, so a 12-second interval is a safe default.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import pandas as pd

from darwin_collector import (
    AdapterAuthError,
    AdapterDataError,
    AdapterError,
    AdapterNetworkError,
    AdapterRateLimitError,
    PaginationMode,
)
from darwin_collector.adapters import BaseAdapter

__all__ = ["MassiveAdapter"]

#: Vendor defaults (code constants, overridable via credentials).
DEFAULT_MASSIVE_BASE_URL = "https://api.massive.com"
DEFAULT_MASSIVE_TIMEOUT = 60

_METHOD_ALIASES = {
    "tickers": "tickers",
    "reference_tickers": "tickers",
    "grouped": "grouped",
    "grouped_daily": "grouped",
    "daily": "grouped",
    "aggs": "aggs",
    "aggregates": "aggs",
    "daily_aggs": "aggs",
}

_TICKER_PARAMS = frozenset(
    {"ticker", "type", "market", "active", "search", "limit", "sort", "order", "locale"}
)
_GROUPED_PARAMS = frozenset({"date", "adjusted", "include_otc"})
_AGGS_PARAMS = frozenset(
    {"ticker", "multiplier", "timespan", "adjusted", "limit", "sort"}
)


class _MassiveHTTPError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"HTTP {status}: {detail}")


class _MassiveNetworkError(Exception):
    pass


def _clean_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Drop empty markers while keeping valid false-y values (0, False)."""
    return {
        key: value
        for key, value in kwargs.items()
        if value is not None and value != "" and value != []
    }


def _first_present(kwargs: Dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in kwargs:
            return kwargs[name]
    return None


def _iso_date(value: Any) -> str:
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _millis_to_date(value: Any) -> Optional[str]:
    try:
        moment = datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    return moment.date().isoformat()


def _bool_text(value: Any) -> Any:
    return "true" if value is True else "false" if value is False else value


class MassiveAdapter(BaseAdapter):
    """Adapter for the Massive / Polygon.io REST API."""

    pagination_mode = PaginationMode.NONE
    key_fields = ("api_key", "token")

    def __init__(self) -> None:
        super().__init__()
        self._credentials: Dict[str, Any] = {}
        self._base_url = DEFAULT_MASSIVE_BASE_URL
        self._timeout = DEFAULT_MASSIVE_TIMEOUT

    def get_source_name(self) -> str:
        return "massive"

    # ------------------------------------------------------------------
    # Auth / lifecycle
    # ------------------------------------------------------------------

    def ensure_ready(self, credentials: Optional[Dict[str, Any]] = None) -> None:
        if self._initialized:
            return

        pool = self._init_key_pool(credentials)
        if pool is None or pool.size == 0:
            raise AdapterAuthError(
                "Massive 需要 credentials['api_key']；由 fetcher 从环境变量解析后传入",
                source="massive",
            )

        self._credentials = dict(credentials or {})
        self._base_url = str(
            self._credentials.get("base_url") or DEFAULT_MASSIVE_BASE_URL
        ).rstrip("/")
        self._timeout = int(
            self._credentials.get("timeout") or DEFAULT_MASSIVE_TIMEOUT
        )
        self._initialized = True
        self._available = True

    def reauth(self) -> None:
        credentials = dict(self._credentials)
        self._initialized = False
        self._reset_key_state()
        self.ensure_ready(credentials)

    def close(self) -> None:
        self._credentials = {}
        self._initialized = False
        self._reset_key_state()

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        if not self._initialized:
            raise AdapterAuthError(
                "Massive 未初始化", source="massive", method=method
            )

        canonical = _METHOD_ALIASES.get(str(method).strip().lower().replace("-", "_"))
        if canonical is None:
            raise AdapterDataError(
                f"Massive 不支持的方法: {method}", source="massive", method=method
            )

        try:
            url = self._build_url(canonical, _clean_kwargs(kwargs))
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterDataError(
                f"Massive 参数错误 ({method}): {exc}",
                source="massive",
                method=method,
            ) from exc

        def invoke(key: Optional[str]) -> pd.DataFrame:
            if not key:
                raise AdapterAuthError(
                    "Massive 缺少 API key", source="massive", method=method
                )
            try:
                return self._get(url, key)
            except (_MassiveHTTPError, _MassiveNetworkError) as exc:
                raise self._to_adapter_error(method, exc) from exc
            except AdapterError:
                raise
            except Exception as exc:
                raise AdapterDataError(
                    f"Massive 数据异常 ({method}): {exc}",
                    source="massive",
                    method=method,
                ) from exc

        return self._run_with_keys(invoke)

    def _build_url(self, canonical: str, kwargs: Dict[str, Any]) -> str:
        params = dict(kwargs)
        next_url = _first_present(params, "next_url", "cursor")
        for name in ("next_url", "cursor"):
            params.pop(name, None)

        if canonical == "tickers":
            path = f"{self._base_url}/v3/reference/tickers"
            query = {key: value for key, value in params.items() if key in _TICKER_PARAMS}
            query.setdefault("market", "stocks")
            query.setdefault("active", True)
            query.setdefault("limit", 1000)
        elif canonical == "grouped":
            date = params.pop("date", None)
            if not date:
                raise AdapterDataError(
                    "Massive grouped 需要 date 参数", source="massive", method="grouped"
                )
            path = (
                f"{self._base_url}/v2/aggs/grouped/locale/us/market/stocks/{_iso_date(date)}"
            )
            query = {
                key: value for key, value in params.items() if key in _GROUPED_PARAMS
            }
            query.setdefault("adjusted", False)
            query.setdefault("include_otc", False)
        else:
            ticker = _first_present(params, "ticker", "symbol")
            if not ticker:
                raise AdapterDataError(
                    "Massive aggs 需要 ticker/symbol 参数", source="massive", method="aggs"
                )
            start_name = next(
                (name for name in ("from", "start_date", "since_ts_millis") if name in params),
                None,
            )
            end_name = next(
                (name for name in ("to", "end_date", "until_ts_millis") if name in params),
                None,
            )
            if start_name is None or end_name is None:
                raise AdapterDataError(
                    "Massive aggs 需要 from/to（或 start_date/end_date）参数",
                    source="massive",
                    method="aggs",
                )
            start = params[start_name]
            end = params[end_name]
            if start_name.endswith("_millis"):
                start = _millis_to_date(start) or start
            if end_name.endswith("_millis"):
                end = _millis_to_date(end) or end
            multiplier = params.pop("multiplier", 1)
            timespan = params.pop("timespan", "day")
            quoted = urllib.parse.quote(str(ticker), safe="")
            path = (
                f"{self._base_url}/v2/aggs/ticker/{quoted}/range/"
                f"{multiplier}/{timespan}/{_iso_date(start)}/{_iso_date(end)}"
            )
            query = {key: value for key, value in params.items() if key in _AGGS_PARAMS}
            query.setdefault("adjusted", False)
            query.setdefault("limit", 5000)

        if next_url is None:
            return self._append_query(path, {k: _bool_text(v) for k, v in query.items()})

        text = str(next_url).strip()
        if text.startswith(("http://", "https://")):
            return self._sanitize_url(text)
        return self._append_query(path, {"cursor": text, **{k: _bool_text(v) for k, v in query.items()}})

    @staticmethod
    def _append_query(url: str, query: Dict[str, Any]) -> str:
        if not query:
            return url
        separator = "&" if "?" in url else "?"
        return url + separator + urllib.parse.urlencode(query, doseq=True)

    def _sanitize_url(self, url: str) -> str:
        """Allow only the configured host (or Polygon's legacy host)."""
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        allowed = {urllib.parse.urlsplit(self._base_url).hostname or "", "api.polygon.io"}
        if host not in allowed:
            raise AdapterDataError(
                f"Massive next_url 主机不被允许: {host}", source="massive"
            )
        # The returned cursor URL may embed an API key; never reuse or expose it.
        query = [
            (key, value)
            for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() != "apikey"
        ]
        return urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), "")
        )

    def _get(self, url: str, key: str) -> pd.DataFrame:
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
                "User-Agent": "darwin-collector-massive",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:2000]
            raise _MassiveHTTPError(int(exc.code), detail) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise _MassiveNetworkError(str(exc)) from exc

        try:
            payload = json.loads(body)
        except (ValueError, TypeError) as exc:
            raise AdapterDataError(
                f"Massive 返回非 JSON 数据: {body[:300]}", source="massive"
            ) from exc
        if not isinstance(payload, dict):
            raise AdapterDataError("Massive 返回结构不是 JSON 对象", source="massive")
        if payload.get("status") == "ERROR":
            raise AdapterDataError(
                f"Massive 请求失败: {payload.get('error')}", source="massive"
            )

        results = payload.get("results") or []
        frame = pd.DataFrame(results)
        frame.attrs["next_url"] = payload.get("next_url")
        frame.attrs["count"] = payload.get("count", len(results))
        frame.attrs["request_id"] = payload.get("request_id")
        return frame

    # ------------------------------------------------------------------
    # Error classification
    # ------------------------------------------------------------------

    def _to_adapter_error(self, method: str, exc: Exception) -> Exception:
        if isinstance(exc, _MassiveHTTPError):
            context = {"status": exc.status, "detail": exc.detail}
            if exc.status == 401:
                self.mark_unavailable()
                return AdapterAuthError(
                    f"Massive 认证失败: {exc.detail}",
                    source="massive",
                    method=method,
                    context=context,
                )
            if exc.status == 403:
                # Valid key, plan excludes the endpoint: deterministic, no retry.
                return AdapterDataError(
                    f"Massive 套餐无权访问: {exc.detail}",
                    source="massive",
                    method=method,
                    context=context,
                )
            if exc.status == 429:
                return AdapterRateLimitError(
                    f"Massive 限流: {exc.detail}",
                    source="massive",
                    method=method,
                    context=context,
                )
            if exc.status >= 500:
                return AdapterNetworkError(
                    f"Massive 服务端错误: {exc.detail}",
                    source="massive",
                    method=method,
                    context=context,
                )
            return AdapterDataError(
                f"Massive 请求错误: {exc.detail}",
                source="massive",
                method=method,
                context=context,
            )
        return AdapterNetworkError(
            f"Massive 网络异常: {exc}", source="massive", method=method
        )
