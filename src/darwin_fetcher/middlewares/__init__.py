#src/darwin_fetcher/middlewares/__init__.py
"""Source-specific clean middleware, one module per source.

Mirrors old-fetch's ``cleaners/middlewares/`` layout: each source owns the
fillers for columns that are missing from raw frames but encoded in the fetch
unit's metadata.  All fillers run at ``order=16`` (after field_transform(15),
before type_conversion(20)) and are no-ops when the target column already
exists, so a single chain serves every clean type of a unit.

``CleanContext`` carries no business identifiers, so the unit context
(source + resolved columns) is passed as declarative ``MiddlewareSpec.params``
from the fetcher tier.  Params must stay plain strings: a callable would
serialize its memory address and break the wrapper's cross-process freshness
gate.

Registration order is part of the fingerprint (the registry sorts by
``(order, registration index)``), so ``SOURCE_MIDDLEWARES`` is a fixed tuple.
When adding a source, append its functions to the end instead of reordering
existing entries.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from darwin_cleaner import MiddlewareOverride

from . import ftshare, fuyao, massive, ohlcvault, yfinance
from ._common import unit_fill_symbol
from .ftshare import ftshare_fill_symbol, ftshare_fill_trade_date
from .massive import massive_fill_trade_date
from .ohlcvault import ohlcvault_fill_symbol
from .fuyao import fuyao_fill_trade_date
from .yfinance import yfinance_fill_trade_date, yfinance_flatten_columns

# Fixed registration order -- see module docstring. Changing this tuple
# changes the middleware fingerprint and triggers a clean rebuild.
SOURCE_MIDDLEWARES = (
    ftshare_fill_trade_date,
    ftshare_fill_symbol,
    ohlcvault_fill_symbol,
    unit_fill_symbol,
    massive_fill_trade_date,
    yfinance_flatten_columns,
    yfinance_fill_trade_date,
    fuyao_fill_trade_date,
)

# Columns read directly by middleware rather than by a contract/rule. The
# engine prunes parquet reads to contract + rule columns, so the fetcher tier
# adds these to ReadOptions.columns explicitly.
EXTRA_READ_COLUMNS: Tuple[str, ...] = tuple(
    dict.fromkeys(
        column
        for module in (ftshare, ohlcvault, massive, yfinance, fuyao)
        for column in module.EXTRA_READ_COLUMNS
    )
)


def middleware_overrides(
    source: str,
    context: Mapping[str, Any] | None = None,
    *,
    for_fingerprint: bool = False,
) -> Dict[str, Any]:
    """Build per-request params for the source middleware.

    ``context`` maps target column -> resolved value for one fetch unit.  On
    the fingerprint path the *declaration* (target column -> record field
    name, e.g. ``unit``) is used instead: it is stable across units and
    processes, while any declaration change still changes the fingerprint.
    """
    values: Dict[str, Any] = {"source": source}
    for column, value in (context or {}).items():
        values[str(column)] = value
    return {
        fn.__name__: MiddlewareOverride(params=dict(values))
        for fn in SOURCE_MIDDLEWARES
    }


__all__ = [
    "EXTRA_READ_COLUMNS",
    "SOURCE_MIDDLEWARES",
    "ftshare",
    "fuyao",
    "ohlcvault",
    "massive",
    "yfinance",
    "ftshare_fill_trade_date",
    "ftshare_fill_symbol",
    "ohlcvault_fill_symbol",
    "unit_fill_symbol",
    "massive_fill_trade_date",
    "yfinance_flatten_columns",
    "yfinance_fill_trade_date",
    "middleware_overrides",
]
