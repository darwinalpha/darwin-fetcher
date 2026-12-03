#src/darwin_fetcher/middlewares/yfinance.py
"""yfinance clean middleware: MultiIndex labels and date/symbol fillers."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ()


@middleware(order=8, version="1")
def yfinance_flatten_columns(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Flatten MultiIndex column labels serialized as "('Field','TICKER')".

    ``stock_us_daily`` uses yfinance's MultiIndex form (ticker per column);
    ``stock_us_hist`` already has flat columns and is a no-op here. Runs before
    field_mapping (order=10) so the mapping rules see plain names.
    """
    if params.get("source") != "yfinance":
        return df
    renamed: Dict[str, str] = {}
    symbol = ""
    for col in df.columns:
        text = str(col).strip()
        if not (text.startswith("(") and text.endswith(")")):
            continue
        parts = [p.strip().strip("'\"") for p in text[1:-1].split(",", 1)]
        if not parts or not parts[0]:
            continue
        renamed[str(col)] = parts[0]
        if len(parts) > 1 and parts[1]:
            symbol = parts[1]
    if not renamed:
        return df
    df = df.rename(columns=renamed)
    if symbol and "symbol" not in df.columns:
        df["symbol"] = symbol
    return df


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
    "yfinance_flatten_columns",
    "yfinance_fill_trade_date",
]
