#src/darwin_fetcher/middlewares/_common.py
"""Source-agnostic clean middleware.

Kept separate from per-source modules so each source file owns only its own
semantics. Filename starts with ``_`` so a directory-style middleware loader
would skip it; fetcher registers it explicitly from ``middlewares/__init__``.
"""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ()


@middleware(order=16, version="1")
def unit_fill_symbol(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``symbol`` from the fetch unit for any source that declares it.

    The unit name is the only place a per-instrument type carries its ticker
    (ftshare/ohlcvault/yfinance/massive/finzdata hist & meta types), so the
    adapter declares ``clean.context.symbol`` and this filler writes it.  No
    source guard is needed: one run serves one source, and ``params`` only
    carries ``symbol`` for the types that declare it.
    """
    if "symbol" in df.columns:
        return df
    value = params.get("symbol")
    if value is not None:
        df["symbol"] = value
    return df


__all__ = ["EXTRA_READ_COLUMNS", "unit_fill_symbol"]
