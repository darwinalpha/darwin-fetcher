#src/darwin_fetcher/middlewares/fuyao.py
"""fuyao clean middleware: columns the REST envelope does not carry.

The 同花顺 endpoints are per-symbol or per-day: the identifier sits in the
request, not in the rows. Statement and event payloads do return `thscode`
(so `symbol` is mapped from it), but snapshot endpoints such as the hot-stock
ranking return no date at all -- the only place the day exists is the fetch
unit tag.
"""

from __future__ import annotations

from typing import Any, Mapping, Tuple

import pandas as pd
from darwin_cleaner import CleanContext, middleware

EXTRA_READ_COLUMNS: Tuple[str, ...] = ()


@middleware(order=16, version="1")
def fuyao_fill_trade_date(
    df: pd.DataFrame, ctx: CleanContext, params: Mapping[str, Any]
) -> pd.DataFrame:
    """Fill ``trade_date`` from the fetch unit for fuyao snapshot types.

    Only the unit value is used: unlike ftshare, fuyao rows carry no timestamp
    to derive from, and the upstream `data.timestamp` is the *response* time
    rather than the trading day the ranking describes.
    """
    if params.get("source") != "fuyao" or "trade_date" in df.columns:
        return df
    unit_date = params.get("trade_date")
    if unit_date is not None:
        df["trade_date"] = unit_date
    return df


__all__ = ["EXTRA_READ_COLUMNS", "fuyao_fill_trade_date"]
