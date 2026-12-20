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
    DEFAULT_EXCHANGE,
    compact_date,
    date_to_millis_end,
    date_to_millis_start,
    exchange_timezone,
    millis_to_date,
)
from zoneinfo import ZoneInfo


def date_to_compact(value: str) -> str:
    """Convert a date to compact YYYYMMDD form (darwin-calendar's alias)."""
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
    """Format epoch milliseconds as a UTC ``YYYY-MM-DD`` string, or None.

    Delegates to ``darwin_calendar.millis_to_date``; the local name is kept
    because vendor adapters read chunk bounds as "millis -> ISO date".
    """
    return millis_to_date(value, tz=timezone.utc)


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
    # Imported here on purpose: core.py pulls exchange_calendars + pandas, and
    # this module is imported by the per-unit path resolver, which must stay
    # light. Only a caller that actually needs a trading day pays for it.
    from darwin_calendar import get_last_trading_day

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
        "datex_ms": date_to_millis_start(compact, tz=tz),
        "datex_ms_end": date_to_millis_end(compact, tz=tz),
    }


# ---------------------------------------------------------------------------
# Timestamp field bundle (single source of truth for manifest + done records)
#
# Every artifact that carries timestamps -- raw/clean manifests, fetch/clean
# done records -- is built from these helpers. The contract is deliberately
# redundant so it serves both humans and machines:
#
#   timezone          IANA zone name (e.g. Asia/Shanghai) for reconstruction;
#   started_at /
#   finished_at       wall-clock in that zone, ISO-8601 with offset (readable);
#   started_at_utc /
#   finished_at_utc   the same instants in canonical UTC "Z" form (sortable);
#   duration_seconds  true elapsed seconds, independent of display timezone.
#
# Keeping the UTC copies is essential: ISO strings with *different* offsets do
# not sort lexicographically by instant (13:00+08:00 < 06:00-05:00 is false).
# All downstream ordering/comparison must use the *_utc fields.
# ---------------------------------------------------------------------------


def exchange_tz_for(source: str, fetch_type: str) -> tzinfo:
    """Exchange tzinfo for one fetch type, falling back to the app timezone.

    A type without an explicit ``exchange`` uses ``app.timezone`` (a real IANA
    zone, Asia/Shanghai by default) rather than darwin-calendar's fixed
    ``UTC+08:00`` offset, so the ``timezone`` field is always a named zone.
    """
    from . import config  # local import: config loads this module indirectly

    cfg = config.type_config(source, fetch_type) or {}
    exchange = cfg.get("exchange")
    if exchange:
        return exchange_timezone(exchange)
    configured = config.setting("app.timezone") or "Asia/Shanghai"
    try:
        return ZoneInfo(str(configured))
    except Exception:  # unknown zone -> named default, never a bare offset
        return ZoneInfo("Asia/Shanghai")


def stamp_fields(
    started_utc: datetime,
    *,
    source: str,
    fetch_type: str,
    finished_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build the timestamp field bundle for a manifest or done record.

    Args:
        started_utc: aware UTC datetime when the unit started.
        source: source name (for exchange lookup).
        fetch_type: fetch type name (for exchange lookup).
        finished_utc: aware UTC datetime when it finished; defaults to now.

    Returns:
        Dict with timezone, started_at/finished_at (local, offset-aware),
        started_at_utc/finished_at_utc (canonical Z), duration_seconds.
    """
    tz = exchange_tz_for(source, fetch_type)
    finished = finished_utc or datetime.now(timezone.utc)
    if started_utc.tzinfo is None:
        started_utc = started_utc.replace(tzinfo=timezone.utc)
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=timezone.utc)
    return {
        "timezone": str(tz),
        "started_at": started_utc.astimezone(tz).isoformat(),
        "finished_at": finished.astimezone(tz).isoformat(),
        "started_at_utc": started_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "finished_at_utc": finished.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "duration_seconds": (finished - started_utc).total_seconds(),
    }


__all__ = [
    "date_to_compact",
    "iso_date",
    "millis_to_iso",
    "date_window_kwargs",
    "last_trading_day",
    "run_date",
    "run_date_params",
    "exchange_tz_for",
    "stamp_fields",
]
