#src/darwin_fetcher/adapters/_util.py
"""Small helpers shared by more than one vendor adapter.

Only genuinely source-agnostic plumbing lives here: dropping empty markers
from SDK kwargs, turning epoch-millisecond chunk bounds into ISO dates, and
mapping framework chunk parameters onto an SDK's ``start`` / ``end`` window.
Anything that depends on one vendor's response envelope or error codes stays in
that vendor's module.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

__all__ = ["clean_kwargs", "date_window_kwargs", "millis_to_iso"]


def clean_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Drop empty markers while preserving valid false-y values (0, False)."""
    return {
        key: value
        for key, value in kwargs.items()
        if value is not None and value != "" and value != []
    }


def millis_to_iso(value: Any) -> Optional[str]:
    """Format epoch milliseconds as a UTC ``YYYY-MM-DD`` string, or None."""
    try:
        moment = datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    return moment.date().isoformat()


def date_window_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Map framework chunk parameters onto the SDK's ``start`` / ``end``.

    ``start_date`` / ``end_date`` pass through as dates; ``since_ts_millis`` /
    ``until_ts_millis`` are epoch-millisecond chunk bounds (the framework's
    integer form) converted to UTC dates. A caller-supplied ``start`` / ``end``
    still wins.
    """
    out = dict(kwargs)
    for chunk_key, sdk_key in (
        ("start_date", "start"),
        ("end_date", "end"),
        ("since_ts_millis", "start"),
        ("until_ts_millis", "end"),
    ):
        if chunk_key not in out:
            continue
        value = out.pop(chunk_key)
        if chunk_key.endswith("_ts_millis"):
            value = millis_to_iso(value)
            if value is None:
                continue
        out.setdefault(sdk_key, value)
    return out
