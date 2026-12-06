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
    """Derive ``trade_date`` from ``ts_millis`` (行情时间戳, UTC+8) for hist types.

    Unit-keyed snapshots declare ``context.trade_date = unit`` and are filled
    by the source-agnostic ``unit_fill_trade_date``, which runs first: their
    ``ts_millis`` is the *capture* instant, not the session day (verified:
    20261127 snapshot -> ts_millis = 20261201). By the time this runs the column
    is already set, so the guard keeps the unit value. All that remains here is
    the vendor-specific timestamp conversion old-fetch did for hist types.
    """
    if params.get("source") != "ftshare" or "trade_date" in df.columns:
        return df
    if "ts_millis" in df.columns:
        df["trade_date"] = (
            pd.to_datetime(df["ts_millis"], unit="ms", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.strftime("%Y%m%d")
        )
    return df


__all__ = ["EXTRA_READ_COLUMNS", "ftshare_fill_trade_date"]
