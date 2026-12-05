#src/darwin_fetcher/adapters/_util.py
"""Small helpers shared by more than one vendor adapter.

Only genuinely source-agnostic plumbing lives here. Date and timestamp
conversions live in :mod:`darwin_fetcher.dates` (``iso_date`` /
``millis_to_iso`` / ``date_window_kwargs``); anything that depends on one
vendor's response envelope or error codes stays in that vendor's module.

这里只放**对多源成立**的胶水代码。日期与时间戳转换见
:mod:`darwin_fetcher.dates`；依赖某个厂商响应信封或错误码的逻辑留在各厂商模块。
"""

from __future__ import annotations

from typing import Any, Dict

__all__ = ["clean_kwargs"]


def clean_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Drop empty markers while preserving valid false-y values (0, False)."""
    return {
        key: value
        for key, value in kwargs.items()
        if value is not None and value != "" and value != []
    }
