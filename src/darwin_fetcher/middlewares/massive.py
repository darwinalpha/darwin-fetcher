#src/darwin_fetcher/middlewares/massive.py
"""massive (Polygon) clean middleware: missing columns from raw payloads."""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ("t",)


@middleware(order=16, version="1")
def massive_fill_trade_date(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Derive ``trade_date`` from Polygon's ``t`` (epoch ms, UTC)."""
    if params.get("source") != "massive" or "trade_date" in df.columns:
        return df
    if "t" in df.columns:
        df["trade_date"] = pd.to_datetime(df["t"], unit="ms", utc=True).dt.strftime("%Y%m%d")
    return df


__all__ = ["EXTRA_READ_COLUMNS", "massive_fill_trade_date"]
