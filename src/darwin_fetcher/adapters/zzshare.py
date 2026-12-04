"""Zzshare adapter (tushare-style REST, sdk-key auth, env ZZSHARE_TOKEN).

Credentials are supplied by the caller via ``ensure_ready(credentials)`` — the
library never reads environment variables. An empty token is allowed: the SDK
falls back to the ``anonymous`` free tier, which covers the uplift / LHB /
plate / sentiment / finance endpoints used here.

Method names are top-level shortcuts on ``DataApi`` (``uplimit_stocks``,
``finance_valuation`` …); dotted paths fall back to the module namespace.
Pagination is ``NONE``: the SDK returns the full result in one call and does
its own retry. The fetcher applies the configured 0.5s request interval.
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

__all__ = ["ZzshareAdapter"]


class ZzshareAdapter(BaseAdapter):
    pagination_mode = PaginationMode.NONE
    key_fields = ("token",)

    def __init__(self) -> None:
        super().__init__()
        self._sdk: Optional[Any] = None
        self._client: Optional[Any] = None
        self._token: Optional[str] = None

    def get_source_name(self) -> str:
        return "zzshare"

    def ensure_ready(self, credentials: Optional[Dict[str, Any]] = None) -> None:
        if self._initialized:
            return
        try:
            import zzshare  # type: ignore
        except ImportError as exc:
            raise AdapterDataError(
                "zzshare SDK 未安装；它已列在 darwin-fetcher 的依赖里，装一次依赖即可",
                source="zzshare",
                context={"error": str(exc)},
            ) from exc

        self._sdk = zzshare
        self._token = (credentials or {}).get("token") or ""
        self._init_key_pool(credentials)
        if self._token:
            self._warm_client(self._build_client)
        else:
            # Anonymous lane: match collect_once's "" cache key so warm-up
            # and all calls share one SDK client.
            self._cached_client("", self._build_client)
        self._initialized = True
        self._available = True

    def _build_client(self, key: str) -> Any:
        return self._sdk.pro_api(token=key or "")

    def reauth(self) -> None:
        self._initialized = False
        self._sdk = None
        self._client = None
        self._reset_key_state()
        if self._token is not None:
            self.ensure_ready({"token": self._token})

    def close(self) -> None:
        self._client = None
        self._sdk = None
        self._token = None
        self._initialized = False
        self._reset_key_state()

    # ------------------------------------------------------------------
    # Core
    # ------------------------------------------------------------------

    def _resolve_method(self, method: str) -> Any:
        obj = self._client
        for part in method.split("."):
            obj = getattr(obj, part, None)
            if obj is None:
                break
        if obj is not None and callable(obj):
            return obj
        # Top-level module shortcut (zzshare.daily) as a fallback.
        obj = self._sdk
        for part in method.split("."):
            obj = getattr(obj, part, None) if obj is not None else None
        if obj is not None and callable(obj):
            return obj
        raise AdapterDataError(
            f"zzshare API 方法不存在: {method}", source="zzshare", method=method
        )

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        if not self._initialized or self._sdk is None:
            raise AdapterAuthError("zzshare 未初始化", source="zzshare", method=method)

        cleaned = {k: v for k, v in kwargs.items() if v not in (None, "", [])}

        def invoke(key: Optional[str]) -> pd.DataFrame:
            # BaseAdapter._cached_client(None, ...) does not cache; use "" as
            # the anonymous lane key so the SDK client is reused across calls.
            self._client = self._cached_client(key or "", self._build_client)
            api_method = self._resolve_method(method)
            try:
                result = api_method(**cleaned)
            except Exception as exc:
                raise self._to_adapter_error(method, exc) from exc
            return self._to_dataframe(result)

        return self._run_with_keys(invoke)

    # ------------------------------------------------------------------
    # Result conversion
    # ------------------------------------------------------------------

    def _to_dataframe(self, data: Any) -> pd.DataFrame:
        if data is None:
            return pd.DataFrame()
        if isinstance(data, pd.DataFrame):
            return data
        if isinstance(data, pd.Series):
            return data.to_frame()
        if isinstance(data, dict):
            # ths_boards / ths_board_members 返回 {date, items, coverage}，
            # 真正的表体在 items 里；其余嵌套 dict 摊平成单行。
            if isinstance(data.get("items"), list):
                return pd.DataFrame(data["items"])
            return pd.DataFrame([data])
        if isinstance(data, (list, tuple)):
            return pd.DataFrame(list(data))
        try:
            return pd.DataFrame([{"value": data}])
        except Exception:
            return pd.DataFrame()

    # ------------------------------------------------------------------
    # Error classification
    # ------------------------------------------------------------------

    def _to_adapter_error(self, method: str, exc: Exception) -> Exception:
        name = type(exc).__name__
        text = str(exc).lower()
        if name in ("ApiAuthError", "ApiHTTPError") or "not authenticated" in text or "auth" in text:
            self.mark_unavailable()
            return AdapterAuthError(f"zzshare 认证失败: {exc}", source="zzshare", method=method)
        if name == "ApiRateLimitError" or "rate" in text or "频率" in text:
            self.mark_unavailable()
            return AdapterRateLimitError(f"zzshare 限流: {exc}", source="zzshare", method=method)
        if name in ("ApiNetworkError", "ApiTimeoutError") or "network" in text or "timeout" in text:
            return AdapterNetworkError(f"zzshare 网络异常: {exc}", source="zzshare", method=method)
        if name in ("ApiParameterError", "ApiBusinessError", "ApiResponseError"):
            return AdapterDataError(f"zzshare 参数/数据错误: {exc}", source="zzshare", method=method)
        return AdapterDataError(f"zzshare 数据异常: {exc}", source="zzshare", method=method)
