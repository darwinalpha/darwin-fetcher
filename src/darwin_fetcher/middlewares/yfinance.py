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
    """Normalize yfinance's MultiIndex labels to the contract's flat layout.

    ``stock_us_daily`` uses yfinance's MultiIndex form (one column per
    field x ticker, serialized as ``"('Close', 'AAPL')"``); ``stock_us_hist``
    already has flat columns and is a no-op here. Runs before field_mapping
    (order=10) so the mapping rules see plain names.

    One ticker (or none) keeps the wide shape: labels lose the ticker part and
    ``symbol`` is filled from it. Several tickers cannot be widened -- every
    ticker would produce an ``Open``/``Close`` column with the same name -- so
    the frame is unpivoted to one row per (ticker, date), which is exactly the
    shape ``stk_ohlcv_us`` expects (``symbol`` is part of its keys).
    """
    if params.get("source") != "yfinance":
        return df

    date_column: str = ""
    by_ticker: Dict[str, Dict[str, str]] = {}
    for col in df.columns:
        text = str(col).strip()
        if not (text.startswith("(") and text.endswith(")")):
            continue
        parts = [p.strip().strip("'\"") for p in text[1:-1].split(",", 1)]
        if not parts or not parts[0]:
            continue
        field = parts[0]
        ticker = parts[1] if len(parts) > 1 else ""
        if not ticker:
            if field.lower() == "date":
                date_column = str(col)
            continue
        by_ticker.setdefault(ticker, {})[field] = str(col)

    if not by_ticker:
        return df

    if len(by_ticker) > 1:
        frames = []
        for ticker, fields in by_ticker.items():
            part = pd.DataFrame(
                {field: df[column] for field, column in fields.items()}
            )
            part["symbol"] = ticker
            if date_column:
                part["Date"] = df[date_column]
            frames.append(part)
        return pd.concat(frames, ignore_index=True)

    ticker, fields = next(iter(by_ticker.items()))
    renamed = {column: field for field, column in fields.items()}
    if date_column:
        renamed[date_column] = "Date"
    df = df.rename(columns=renamed)
    if "symbol" not in df.columns:
        df["symbol"] = ticker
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
