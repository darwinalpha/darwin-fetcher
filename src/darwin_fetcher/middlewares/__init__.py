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
unit (``symbol`` or ``trade_date``) is source-agnostic and is served by
``unit_fill_symbol`` / ``unit_fill_trade_date``.  These two unit-constant
fillers register *before* the derivation fillers so the declared unit value
wins; a source filler then no-ops on the already-present column.

``CleanContext`` carries no business identifiers, so the unit context
(source + resolved columns) is passed as declarative ``MiddlewareSpec.params``
from the fetcher tier.  Params must stay plain strings: a callable would
serialize its memory address and break cross-process runs.  ``source`` is
reserved by this tier and cannot be used as a context column name (see
``config.clean_field_rules``).

Registration order determines the execution plan (the registry sorts by
``(order, registration index)``), so ``SOURCE_MIDDLEWARES`` is a fixed tuple.
When adding a source, append its functions to the end instead of reordering
existing entries.  (There is no fingerprint gate anymore -- freshness is
hash-only -- but execution order still follows this tuple.)
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from darwin_cleaner import MiddlewareOverride, ReadOptions

from . import ftshare, massive, yfinance
from ._common import unit_fill_symbol, unit_fill_trade_date
from .ftshare import ftshare_fill_trade_date
from .massive import massive_fill_trade_date
from .yfinance import yfinance_fill_trade_date, yfinance_flatten_columns

# Fixed registration order -- see module docstring. The engine executes
# middlewares in this order; append new sources at the end. The two unit-constant
# fillers stay ahead of every derivation filler: a declared unit value wins, and
# a derivation filler no-ops on the already-present column.
SOURCE_MIDDLEWARES = (
    unit_fill_symbol,
    unit_fill_trade_date,
    ftshare_fill_trade_date,
    massive_fill_trade_date,
    yfinance_flatten_columns,
    yfinance_fill_trade_date,
)

# Columns read directly by middleware rather than by a contract/rule. The
# engine prunes parquet reads to contract + rule columns, so the fetcher tier
# adds these to ReadOptions.extra_columns explicitly.
EXTRA_READ_COLUMNS: Tuple[str, ...] = tuple(
    dict.fromkeys(
        column
        for module in (ftshare, massive, yfinance)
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
) -> Dict[str, Any]:
    """Build per-request params for the source middleware.

    ``context`` maps target column -> resolved value for one fetch unit
    (e.g. from ``cleaner.resolve_context``).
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
    "massive",
    "yfinance",
    "ftshare_fill_trade_date",
    "unit_fill_symbol",
    "unit_fill_trade_date",
    "massive_fill_trade_date",
    "yfinance_flatten_columns",
    "yfinance_fill_trade_date",
    "middleware_overrides",
    "read_options_for",
]
