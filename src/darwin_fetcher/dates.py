#src/darwin_fetcher/dates.py
"""Date helpers: thin wrapper over darwin-calendar.

The reference implementation's ``utils/dates.py`` mixed three responsibilities. The calendar part now
lives in the published ``darwin-calendar`` library; this module only keeps the
date-format normalization used by the fetch pipeline.
"""

from __future__ import annotations

from typing import Optional, Tuple

from darwin_calendar import (
    compact_date,
    get_last_trading_day,
    normalize_date,
)


def normalize_date_input(value: str) -> str:
    """Normalize a single date string to ISO form (YYYY-MM-DD)."""
    return normalize_date(value)


def date_to_compact(value: str) -> str:
    """Convert a date to compact YYYYMMDD form."""
    return compact_date(value)


def last_trading_day(*, now=None, cutoff_hours: float = 3.0) -> str:
    """Return the last ready trading day (delegates to darwin-calendar)."""
    return get_last_trading_day(now=now, cutoff_hours=cutoff_hours)


__all__ = ["normalize_date_input", "date_to_compact", "last_trading_day"]
