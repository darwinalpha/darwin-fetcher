#src/darwin_fetcher/dates.py
"""Date helpers: thin wrapper over darwin-calendar.

The reference implementation's ``utils/dates.py`` mixed three responsibilities. The calendar part now
lives in the published ``darwin-calendar`` library; this module keeps the
date-format normalization used by the fetch pipeline, the *run date* helpers
that back the ``datex`` template placeholders, and the **source-agnostic date
conversions shared by vendor adapters** (``iso_date`` / ``millis_to_iso`` /
``date_window_kwargs``) -- these were previously scattered under
``adapters/_util.py`` and one vendor module.

参考实现的 ``utils/dates.py`` 混杂了三类职责。日历部分已迁至已发布的
``darwin-calendar`` 库；本模块保留 fetch 管线使用的日期归一化、支撑 ``datex``
模板占位符的运行日助手，以及**多个 vendor 适配器共用的、与源无关的日期转换**
（``iso_date`` / ``millis_to_iso`` / ``date_window_kwargs``）——它们原先散落在
``adapters/_util.py`` 与某个 vendor 模块中。

Two date concepts live side by side here:

``date``
    A **trading day** the caller asked for (or, when the type declares
    ``--date`` and the caller omitted it, the last trading day of the type's
    exchange). It is reproducible and back-testable.

``datex``
    The **run day** -- the wall-clock day on which the script ran, expressed in
    the exchange's timezone. It is not tied to any CLI argument and always has
    a value, which makes it the right key for snapshot/meta types that describe
    "the state of the world when we looked", not "the state on trading day X".
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo
from typing import Any, Dict, Optional

from darwin_calendar import (
    CST,
    CalendarError,
    DEFAULT_EXCHANGE,
    UnknownExchangeError,
    compact_date,
    get_calendar,
    get_last_trading_day,
    normalize_date,
)


def normalize_date_input(value: str) -> str:
    """Normalize a single date string to ISO form (YYYY-MM-DD)."""
    return normalize_date(value)


def date_to_compact(value: str) -> str:
    """Convert a date to compact YYYYMMDD form."""
    return compact_date(value)


# ---------------------------------------------------------------------------
# Source-agnostic conversions shared by vendor adapters
#
# These live here rather than under a single adapter because more than one
# vendor needs them and their semantics depend on no SDK's envelope: formatting
# a compact date for a URL, turning epoch-millisecond chunk bounds into ISO
# dates, and mapping the framework's chunk parameters onto an SDK's
# ``start`` / ``end`` window. Vendor-specific timezone handling (ftshare's
# UTC+8, Polygon's ``t``) stays in that vendor's module.
# ---------------------------------------------------------------------------


def iso_date(value: Any) -> str:
    """Format a value as an ISO ``YYYY-MM-DD`` date.

    A compact ``YYYYMMDD`` digit string is expanded to ``YYYY-MM-DD``; any
    other value is stringified and returned unchanged, so an already-ISO or
    free-form value passes through untouched.
    """
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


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


def exchange_timezone(exchange: Optional[str] = None) -> tzinfo:
    """Return the timezone of a Darwin exchange label.

    The label is the one declared by a fetch type's ``exchange`` field
    (``SSE`` / ``HKEX`` / ``NYSE`` / ...). An unknown or missing label falls
    back to UTC+8, the zone the legacy millisecond helpers use, so a typo in a
    config degrades to the historical behaviour instead of raising.

    返回交易所标签对应的时区。标签未知或缺失时回退到 UTC+8，保持与旧版毫秒
    助手一致的行为，避免配置笔误直接抛错。
    """
    if not exchange:
        return CST
    try:
        return get_calendar(str(exchange)).tz
    except (UnknownExchangeError, CalendarError, KeyError, ValueError):
        return CST


def last_trading_day(
    *,
    exchange: Optional[str] = None,
    now=None,
    cutoff_hours: float = 3.0,
) -> str:
    """Return the last ready trading day of ``exchange`` (default: SSE).

    Delegates to darwin-calendar. The exchange matters: at 19:30 Beijing time
    the Chinese session of the day is already complete, while the US session of
    the same calendar day is still running, so the two markets legitimately
    report different "latest available" days.
    """
    return get_last_trading_day(
        exchange=exchange or DEFAULT_EXCHANGE,
        cutoff_hours=cutoff_hours,
        now=now,
    )


def run_date(
    exchange: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
) -> str:
    """Return the run day (YYYY-MM-DD) in the exchange's timezone.

    The run day is the calendar day on which the script happens to execute,
    seen from the exchange's point of view. At 2026-12-04 19:30 Beijing time
    the SSE run day is ``2026-12-04`` while the NYSE run day is still
    ``2026-12-04`` -- and at 07:00 Beijing time the two differ by a full day.
    """
    tz = exchange_timezone(exchange)
    moment = now if now is not None else datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).strftime("%Y-%m-%d")


def _millis_for_day(day_compact: str, tz: tzinfo, *, end: bool) -> int:
    """Return the epoch-millisecond bound of a day in the given timezone."""
    parsed = datetime.strptime(day_compact, "%Y%m%d")
    if end:
        local = parsed.replace(
            hour=23, minute=59, second=59, microsecond=999000, tzinfo=tz
        )
    else:
        local = parsed.replace(tzinfo=tz)
    return int(local.timestamp() * 1000)


def run_date_params(
    exchange: Optional[str] = None,
    *,
    now: Optional[datetime] = None,
    day: Optional[str] = None,
) -> Dict[str, Any]:
    """Return the ``datex`` placeholder set for one run.

    ``datex``
        Run day in ISO form (``YYYY-MM-DD``).
    ``datex_c``
        Run day in compact form (``YYYYMMDD``) -- the shape path templates use.
    ``datex_ms`` / ``datex_ms_end``
        Epoch milliseconds at 00:00:00.000 / 23:59:59.999 of the run day,
        **in the exchange's timezone**. These differ from ``start_date_ms`` /
        ``end_date_ms`` (always UTC+8) for every exchange outside UTC+8.

    ``day`` pins the run day to an explicit value; it is how the shell wrapper
    keeps the path-resolving process and the fetching process on the same day
    even when they straddle local midnight.
    """
    tz = exchange_timezone(exchange)
    if day:
        compact = compact_date(day)
    else:
        compact = run_date(exchange, now=now).replace("-", "")
    return {
        "datex": f"{compact[:4]}-{compact[4:6]}-{compact[6:]}",
        "datex_c": compact,
        "datex_ms": _millis_for_day(compact, tz, end=False),
        "datex_ms_end": _millis_for_day(compact, tz, end=True),
    }


__all__ = [
    "normalize_date_input",
    "date_to_compact",
    "iso_date",
    "millis_to_iso",
    "date_window_kwargs",
    "exchange_timezone",
    "last_trading_day",
    "run_date",
    "run_date_params",
]
