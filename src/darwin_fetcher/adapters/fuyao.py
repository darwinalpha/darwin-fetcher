"""Fuyao (HiThink / 同花顺金融数据) adapter.

The upstream service is a plain REST API (`https://fuyao.aicubes.cn`) with a
single `X-api-key` header and a uniform envelope::

    {"code": 0, "message": "success", "request_id": "...", "data": {...}}

Every business result -- including failures -- comes back as HTTP 200, so the
only meaningful status is `code`. `data.item` is the row array; a few
cross-section endpoints (e.g. dragon-tiger) return named sub-lists instead,
which `_to_frame` flattens by picking the first list value.

There is no SDK to wrap: the official Python client is a monorepo script
(`python/toolkit/fuyao/scripts/fuyao_client.py`) that is not importable as a
package and reads its key from a global credential resolver, which would bypass
the library-level key pool. Calling REST directly keeps key rotation and
credential injection in one place.

Pagination is `NONE`: every endpoint used here returns the full result set in
one response (or is batched by the caller through `thscodes`).

**Why this file lives in darwin-fetcher, not darwin-collector**: the endpoint
routes, the business-code table and the envelope shape are vendor knowledge
that only this project consumes. darwin-collector owns the engine (retry,
rate limiting, pagination, key rotation) and the ``BaseAdapter`` contract;
it accepts any subclass through ``AdapterManager.register()``, so a consumer
can keep its vendor glue on its own side.
"""

from typing import Any, Dict, Optional

import pandas as pd

from darwin_collector import (
    AdapterAuthError,
    AdapterDataError,
    AdapterNetworkError,
    AdapterRateLimitError,
    PaginationMode,
)
from darwin_collector.adapters import BaseAdapter

__all__ = ["FuyaoAdapter"]

#: Vendor defaults. Code constants (not config): a caller overrides them by
#: passing ``base_url`` / ``timeout`` in the credentials dict.
DEFAULT_BASE_URL = "https://fuyao.aicubes.cn"
DEFAULT_TIMEOUT = 30

# Business codes: 2xxx = credential/permission, 4001 = throttled,
# 1xxx = caller-side parameter error, 5xxx = upstream transient.
_AUTH_CODES = {2001, 2003}
_RATE_CODES = {4001}
_PARAM_CODES = {1001, 1002, 1003, 1004}
_UPSTREAM_CODES = {5001, 5002, 5003}

# Business-empty responses: `adjustment_factors` returns code=3002 with
# "No adjustment events" when a thscode has no corporate-action events at all.
# That is a legitimate empty result (like a sparse adjustment factor day), not
# an upstream failure; treating it as empty avoids burning the cross-day
# fail/empty attempt budget on permanently eventless symbols.
_EMPTY_EVENT_METHODS = frozenset({"adjustment_factors"})
_EMPTY_EVENT_CODES = frozenset({3002})
_EMPTY_EVENT_MESSAGE = "no adjustment events"


class FuyaoAdapter(BaseAdapter):
    pagination_mode = PaginationMode.NONE
    key_fields = ("api_key", "api_keys", "token")

    #: Capability name -> REST path. Config `method:` values must be one of
    #: these keys; the path is never built from user input.
    ROUTES: Dict[str, str] = {
        # meta
        "tickers_search": "/api/meta/tickers/search",
        "tickers_list": "/api/meta/tickers/list",
        # prices
        "prices_snapshot": "/api/a-share/prices/snapshot",
        "prices_historical": "/api/a-share/prices/historical",
        "prices_historical_batch": "/api/a-share/prices/historical-batch",
        # corporate actions (raw event stream, not a computed factor)
        "adjustment_factors": "/api/a-share/corporate-actions/adjustment-factors",
        # financial statements
        "income_statements": "/api/a-share/financials/income-statements",
        "balance_sheets": "/api/a-share/financials/balance-sheets",
        "cash_flow_statements": "/api/a-share/financials/cash-flow-statements",
        "financial_indicators": "/api/a-share/financials/indicators",
        # calendar
        "trading_days": "/api/a-share/calendar/trading-days",
        # index
        "ths_index_list": "/api/a-share-index/catalog/ths-index-list",
        "ths_index_constituents": "/api/a-share-index/constituents/ths-stock-list",
        "index_prices_historical": "/api/a-share-index/prices/historical",
        # valuations
        "valuations_snapshot": "/api/a-share/valuations/snapshot",
        # special data
        "ipo_calendar": "/api/a-share/ipo/calendar-list",
        "abnormal_monitor": "/api/a-share/special-data/abnormal-monitor-list",
        "auction_snapshot": "/api/a-share/auction/snapshot",
        "limit_up_pool": "/api/a-share/special-data/limit-up-pool",
        "limit_down_pool": "/api/a-share/special-data/limit-down-pool",
        "limit_break_pool": "/api/a-share/special-data/limit-break-pool",
        "limit_up_ladder": "/api/a-share/special-data/limit-up-ladder",
        "hot_stock_list": "/api/a-share/special-data/hot-stock-list",
        "hot_stock_list_history": "/api/a-share/special-data/hot-stock-list-history",
        "dragon_tiger_list": "/api/a-share/special-data/dragon-tiger-list",
    }

    def __init__(self) -> None:
        super().__init__()
        self._requests: Optional[Any] = None
        self._base_url: str = DEFAULT_BASE_URL
        self._timeout: float = DEFAULT_TIMEOUT
        self._credentials: Dict[str, Any] = {}

    def get_source_name(self) -> str:
        return "fuyao"

    # ------------------------------------------------------------------
    # Auth / init
    # ------------------------------------------------------------------

    def ensure_ready(self, credentials: Optional[Dict[str, Any]] = None) -> None:
        if self._initialized:
            return

        pool = self._init_key_pool(credentials)
        if pool is None or pool.size == 0:
            raise AdapterAuthError(
                "Fuyao 需要 credentials['api_key']（由 fetcher 从环境变量 THS_TOKEN 解析后传入；适配器自身不读环境）",
                source="fuyao",
            )

        try:
            import requests  # type: ignore
        except ImportError as exc:
            raise AdapterDataError(
                "requests 未安装；darwin-fetcher 的依赖里应包含 requests>=2.31",
                source="fuyao",
                context={"error": str(exc)},
            ) from exc

        data = dict(credentials or {})
        self._requests = requests
        self._credentials = data
        self._base_url = str(data.get("base_url", DEFAULT_BASE_URL)).rstrip("/")
        self._timeout = data.get("timeout", DEFAULT_TIMEOUT)
        self._warm_client(self._build_client)
        self._initialized = True
        self._available = True

    def reauth(self) -> None:
        self._initialized = False
        self._reset_key_state()
        self.ensure_ready(self._credentials)

    def close(self) -> None:
        self._requests = None
        self._credentials = {}
        self._initialized = False
        self._reset_key_state()

    def _build_client(self, key: str) -> Any:
        session = self._requests.Session()
        session.headers.update({"X-api-key": key, "Accept": "application/json"})
        return session

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        if not self._initialized or self._requests is None:
            raise AdapterAuthError("Fuyao 未初始化", source="fuyao", method=method)

        path = self.ROUTES.get(method)
        if path is None:
            raise AdapterDataError(
                f"Fuyao 未知能力: {method}",
                source="fuyao",
                method=method,
                context={"known": sorted(self.ROUTES)},
            )

        params = {
            key: value
            for key, value in kwargs.items()
            if value not in (None, "", [], ())
        }

        def invoke(key: Optional[str]) -> pd.DataFrame:
            session = self._cached_client(key, self._build_client)
            url = f"{self._base_url}{path}"
            try:
                response = session.get(url, params=params, timeout=self._timeout)
            except Exception as exc:  # requests raises a family of transport errors
                raise AdapterNetworkError(
                    f"Fuyao 网络异常: {exc}", source="fuyao", method=method
                ) from exc

            if response.status_code in (401, 403):
                raise AdapterAuthError(
                    f"Fuyao 认证失败 (HTTP {response.status_code})",
                    source="fuyao",
                    method=method,
                )
            if response.status_code == 429:
                raise AdapterRateLimitError(
                    "Fuyao 限流 (HTTP 429)", source="fuyao", method=method
                )

            try:
                body = response.json()
            except Exception as exc:
                raise AdapterNetworkError(
                    f"Fuyao 响应不是 JSON (HTTP {response.status_code}): {exc}",
                    source="fuyao",
                    method=method,
                ) from exc

            code = body.get("code")
            if code != 0:
                if self._is_business_empty(method, code, body):
                    return pd.DataFrame()
                raise self._business_error(method, code, body)

            return self._to_frame(body.get("data"))

        return self._run_with_keys(invoke)

    # ------------------------------------------------------------------
    # Response / error handling
    # ------------------------------------------------------------------

    def _to_frame(self, data: Any) -> pd.DataFrame:
        """Flatten the envelope's `data` into rows.

        `item` is the normal row array. Dragon-tiger style responses instead
        carry named sub-lists (`stock_items`, `hot_money_items`); take the
        first list of dicts so a caller still gets a table back rather than an
        opaque one-row blob.
        """
        if data is None:
            return pd.DataFrame()
        if isinstance(data, list):
            return self._to_dataframe(data)
        if not isinstance(data, dict):
            return self._to_dataframe(data)

        item = data.get("item")
        if isinstance(item, list):
            return self._to_dataframe(item)
        if isinstance(item, dict):
            return self._to_dataframe([item])

        for value in data.values():
            if isinstance(value, list) and (not value or isinstance(value[0], dict)):
                return self._to_dataframe(value)

        scalar = {
            key: value
            for key, value in data.items()
            if not isinstance(value, (list, dict))
        }
        return self._to_dataframe([scalar]) if scalar else pd.DataFrame()

    @staticmethod
    def _is_business_empty(method: str, code: Any, body: Dict[str, Any]) -> bool:
        """Return True only for the documented 'no events' business-empty case.

        Scoped to method + code + message so an unrelated 3002 from another
        endpoint (or with a different message) still surfaces as an error.
        """
        if method not in _EMPTY_EVENT_METHODS or code not in _EMPTY_EVENT_CODES:
            return False
        return _EMPTY_EVENT_MESSAGE in str(body.get("message") or "").lower()

    def _business_error(self, method: str, code: Any, body: Dict[str, Any]) -> Exception:
        message = str(body.get("message") or "")
        request_id = body.get("request_id")
        suffix = f" [code={code} request_id={request_id}]"

        if code in _AUTH_CODES:
            return AdapterAuthError(
                f"Fuyao 认证/权限错误: {message}{suffix}", source="fuyao", method=method
            )
        if code in _RATE_CODES:
            return AdapterRateLimitError(
                f"Fuyao 限流: {message}{suffix}", source="fuyao", method=method
            )
        if code in _UPSTREAM_CODES:
            return AdapterNetworkError(
                f"Fuyao 上游暂不可用: {message}{suffix}", source="fuyao", method=method
            )
        if code in _PARAM_CODES:
            return AdapterDataError(
                f"Fuyao 参数错误: {message}{suffix}", source="fuyao", method=method
            )
        return AdapterDataError(
            f"Fuyao 业务错误: {message}{suffix}", source="fuyao", method=method
        )
