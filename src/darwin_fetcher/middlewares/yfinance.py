#src/darwin_fetcher/middlewares/yfinance.py
"""yfinance clean middleware: date filler."""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ()


@middleware(order=16, version="1")
def yfinance_fill_trade_date(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Derive ``trade_date`` from ``Date`` (tz-aware timestamp)."""
    if params.get("source") != "yfinance" or "trade_date" in df.columns:
        return df
    if "Date" in df.columns:
        df["trade_date"] = pd.to_datetime(df["Date"], utc=True, errors="coerce").dt.strftime("%Y%m%d")
    return df


__all__ = [
    "EXTRA_READ_COLUMNS",
    "yfinance_fill_trade_date",
]
