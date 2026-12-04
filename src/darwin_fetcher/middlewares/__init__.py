#src/darwin_fetcher/middlewares/__init__.py
"""Source-specific clean middleware, one module per source.

Mirrors old-fetch's ``cleaners/middlewares/`` layout: each source owns the
fillers for columns that are missing from raw frames but encoded in the fetch
unit's metadata.  Fillers run at ``order=16`` (after field_transform(15),
before type_conversion(20)) and are no-ops when the target column already
exists, so a single chain serves every clean type of a unit.  The one exception
is yfinance's label normalizer at ``order=8``: renaming has to happen before
field_mapping (order=10).

Only genuinely vendor-shaped rules live here: a timestamp column that must be
converted with the vendor's own unit/timezone (``ts_millis``, Polygon ``t``,
yfinance ``Date``) or MultiIndex labels.  Filling a column straight from the
unit (``symbol``, or a date the rows cannot carry) is source-agnostic and is
served by ``unit_fill_symbol`` / the source's ``trade_date`` filler.

``CleanContext`` carries no business identifiers, so the unit context
(source + resolved columns) is passed as declarative ``MiddlewareSpec.params``
from the fetcher tier.  Params must stay plain strings: a callable would
serialize its memory address and break the wrapper's cross-process freshness
gate.  ``source`` is reserved by this tier and cannot be used as a context
column name (see ``config.clean_field_rules``).

Registration order is part of the fingerprint (the registry sorts by
``(order, registration index)``), so ``SOURCE_MIDDLEWARES`` is a fixed tuple.
When adding a source, append its functions to the end instead of reordering
existing entries.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from darwin_cleaner import MiddlewareOverride, ReadOptions

from . import ftshare, fuyao, massive, yfinance
from ._common import unit_fill_symbol
from .ftshare import ftshare_fill_trade_date
from .massive import massive_fill_trade_date
from .fuyao import fuyao_fill_trade_date
from .yfinance import yfinance_fill_trade_date, yfinance_flatten_columns

# Fixed registration order -- see module docstring. Changing this tuple
# changes the middleware fingerprint and triggers a clean rebuild.
SOURCE_MIDDLEWARES = (
    ftshare_fill_trade_date,
    unit_fill_symbol,
    massive_fill_trade_date,
    yfinance_flatten_columns,
    yfinance_fill_trade_date,
    fuyao_fill_trade_date,
)

# Columns read directly by middleware rather than by a contract/rule. The
# engine prunes parquet reads to contract + rule columns, so the fetcher tier
# adds these to ReadOptions.extra_columns explicitly.
EXTRA_READ_COLUMNS: Tuple[str, ...] = tuple(
    dict.fromkeys(
        column
        for module in (ftshare, massive, yfinance, fuyao)
        for column in module.EXTRA_READ_COLUMNS
    )
)

# Sources whose raw parquet cannot be column-pruned: yfinance writes MultiIndex
# labels as "('Field','TICKER')" strings, so the columns a contract finally needs
# only exist after ``yfinance_flatten_columns`` renames them -- a prune based on
# contract/rule names would drop every label column.
READ_ALL_SOURCES: Tuple[str, ...] = ("yfinance",)


def read_options_for(source: str) -> ReadOptions:
    """Read options for one source's clean run.

    The engine derives the columns it needs from the contracts and rules; the
    middleware tier only has to declare the two exceptions -- columns a
    middleware reads directly (``EXTRA_READ_COLUMNS``) and sources whose labels
    only become final after a middleware rewrite (``READ_ALL_SOURCES``).
    """
    return ReadOptions(
        extra_columns=EXTRA_READ_COLUMNS,
        derive_columns=source not in READ_ALL_SOURCES,
    )


def middleware_overrides(
    source: str,
    context: Mapping[str, Any] | None = None,
    *,
    declaration: bool = False,
) -> Dict[str, Any]:
    """Build per-request params for the source middleware.

    ``context`` maps target column -> resolved value for one fetch unit.  With
    ``declaration=True`` the *declaration* (target column -> record field name,
    e.g. ``unit``) is passed instead: it is stable across units and processes,
    while any declaration change still changes the fingerprint, so the
    fingerprint path sees the same params shape as a real run.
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
    "READ_ALL_SOURCES",
    "SOURCE_MIDDLEWARES",
    "ftshare",
    "fuyao",
    "massive",
    "yfinance",
    "ftshare_fill_trade_date",
    "unit_fill_symbol",
    "massive_fill_trade_date",
    "yfinance_flatten_columns",
    "yfinance_fill_trade_date",
    "fuyao_fill_trade_date",
    "middleware_overrides",
    "read_options_for",
]
