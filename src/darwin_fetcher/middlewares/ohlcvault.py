#src/darwin_fetcher/middlewares/ohlcvault.py
"""ohlcvault clean middleware: missing columns encoded in the fetch unit."""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ()


@middleware(order=16, version="1")
def ohlcvault_fill_symbol(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``symbol`` from the fetch unit for hist types."""
    if params.get("source") != "ohlcvault" or "symbol" in df.columns:
        return df
    value = params.get("symbol")
    if value is not None:
        df["symbol"] = value
    return df


__all__ = ["EXTRA_READ_COLUMNS", "ohlcvault_fill_symbol"]
