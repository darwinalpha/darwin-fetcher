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
    if "symbol" not in df.columns:
        value = params.get("symbol")
        if value is None:
            return df
        df["symbol"] = value
    suffix = params.get("symbol_suffix")
    if suffix:
        # Restore the canonical exchange suffix stripped by the fetch loop
        # (e.g. ``A`` -> ``A.US``). Idempotent: already-suffixed values stay.
        df["symbol"] = df["symbol"].map(
            lambda v: v
            if pd.isna(v) or str(v).upper().endswith(str(suffix).upper())
            else f"{v}{suffix}"
        )
    return df


@middleware(order=16, version="1")
def unit_fill_trade_date(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``trade_date`` from the fetch unit -- the single unit-constant entry.

    Two shapes declare it via ``clean.context`` and are resolved by
    ``cleaner.resolve_context`` into ``params['trade_date']``:

    - snapshots (yfinance.info/financials, finzdata.profile/fundamentals),
      whose run day lives in the fetch done record's path (``data_path_run_day``);
    - unit-keyed daily captures (ftshare.stock_snapshot, fuyao.stock_hot_daily),
      whose ``unit`` *is* the trading day.

    Registered before the source-specific derivation fillers so the unit value
    wins: those fillers see the column already set and no-op. Mirrors
    ``unit_fill_symbol``; a no-op when the column exists or no value was
    declared.
    """
    if "trade_date" in df.columns:
        return df
    value = params.get("trade_date")
    if value is not None:
        df["trade_date"] = value
    return df


__all__ = ["EXTRA_READ_COLUMNS", "unit_fill_symbol", "unit_fill_trade_date"]
