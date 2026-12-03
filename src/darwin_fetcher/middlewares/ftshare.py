#src/darwin_fetcher/middlewares/ftshare.py
"""ftshare clean middleware: missing columns encoded in the fetch unit."""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ("ts_millis",)


@middleware(order=16, version="1")
def ftshare_fill_trade_date(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``trade_date`` when the raw frame has no such column.

    - ``params["trade_date"]`` (from the fetch unit) is the trading day for
      snapshot types: their ``ts_millis`` is the *capture* instant, not the
      session day (verified: 20261127 snapshot -> ts_millis = 20261201).
    - otherwise derive from ``ts_millis`` (行情时间戳, UTC+8), as old-fetch did
      for hist types.
    """
    if params.get("source") != "ftshare" or "trade_date" in df.columns:
        return df
    unit_date = params.get("trade_date")
    if unit_date is not None:
        df["trade_date"] = unit_date
    elif "ts_millis" in df.columns:
        df["trade_date"] = (
            pd.to_datetime(df["ts_millis"], unit="ms", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.strftime("%Y%m%d")
        )
    return df


@middleware(order=16, version="1")
def ftshare_fill_symbol(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``symbol`` from the fetch unit (filename == symbol)."""
    if params.get("source") != "ftshare" or "symbol" in df.columns:
        return df
    value = params.get("symbol")
    if value is not None:
        df["symbol"] = value
    return df


__all__ = ["EXTRA_READ_COLUMNS", "ftshare_fill_trade_date", "ftshare_fill_symbol"]
