"""Loop handlers for the fetch batch's auto symbol expansion.

Built on ``darwin-handler``: each loop is a plain ``(params, ctx) -> items``
handler registered in :data:`LOOP_REGISTRY` by its full ID. An adapter type
declares its inner-dimension items with ``loop``; the value is a handler
reference (short name, ``namespace::name`` ID, or ``module:function`` import
path). An empty ``loop`` dispatches :data:`DEFAULT_LOOP`.

``params`` carries the lazy default auto expansion (the region's stock
universe), ``ctx`` carries the stage environment. A filter handler consumes
``params["auto"]``; a handler that walks a different universe asks
``darwin_symbols`` for it directly.

The module stays import-light on purpose: ``config.load_config`` imports the
registry to validate loop names, and path resolution must not pull pandas or
darwin-symbols. Heavy imports live inside the functions.
"""

from __future__ import annotations

import contextlib
import io
from typing import Any, List

from darwin_handler import Registry, dispatch, handler, spec_from

__all__ = [
    "LOOP_HANDLERS",
    "LOOP_REGISTRY",
    "DEFAULT_LOOP",
    "AutoSymbols",
    "resolve_symbols",
    "loop_symbols_from_stock_code",
    "loop_symbols_from_stock_code_no_bj",
    "loop_strip_region_suffix",
    "REGION_SYMBOL_SUFFIX",
    "loop_index_code",
    "loop_global_index_code",
    "loop_symbols_from_etf_code",
    "loop_tufile_keys",
]


def _region_frame(region: str, symbol_type: str) -> Any:
    """Symbols of one type for a region (compiled-in 100.* table when global)."""
    from darwin_symbols import get_static_codes, get_symbols

    if region == "global":
        frame = get_static_codes(type=symbol_type)
        return frame[frame["symbol"].astype(str).str.startswith("100.")]
    return get_symbols(region=region, type=symbol_type)


class AutoSymbols:
    """Lazy default auto expansion so index/ETF handlers never load stocks."""

    def __init__(self, region: str) -> None:
        self.region = region
        self._frame: Any = None

    def frame(self) -> Any:
        if self._frame is None:
            self._frame = _region_frame(self.region, "stock")
        return self._frame


@handler(id="darwin_fetcher.loops::loop_symbols_from_stock_code", hook="fetch.loop")
def loop_symbols_from_stock_code(params: Any, ctx: Any) -> Any:
    """All stocks of the region (the plain auto universe)."""
    return params["auto"].frame()


@handler(id="darwin_fetcher.loops::loop_symbols_from_stock_code_no_bj", hook="fetch.loop")
def loop_symbols_from_stock_code_no_bj(params: Any, ctx: Any) -> Any:
    """All stocks of the region except Beijing Stock Exchange (``.BJ``).

    Filters on both the ``.BJ`` suffix and the ``exchange`` column so a code
    table that labels the exchange instead of the suffix is handled too.
    """
    auto = params["auto"].frame()
    symbols = auto["symbol"].astype(str).str.upper()
    mask = ~symbols.str.endswith(".BJ")
    if "exchange" in auto.columns:
        mask &= auto["exchange"].astype(str).str.upper().ne("BJ")
    return auto[mask]


REGION_SYMBOL_SUFFIX = {"us": ".US", "hk": ".HK"}


@handler(id="darwin_fetcher.loops::loop_strip_region_suffix", hook="fetch.loop")
def loop_strip_region_suffix(params: Any, ctx: Any) -> Any:
    """Stock universe with the region's exchange suffix removed.

    ``darwin-symbols`` keys are suffixed (``A.US``, ``00700.HK``), while US
    vendors (FinzData / Massive / yfinance) expect bare tickers (``A``). The
    suffix comes from ``ctx['region']`` via :data:`REGION_SYMBOL_SUFFIX` and
    can be overridden with ``ctx['strip_suffix']``. The clean tier restores
    ``.US`` via its ``symbol_suffix`` declaration.

    HK vendors (OHLCVault / TickFlow) require ``.HK`` and expect ``.HK`` clean
    outputs, so their types do NOT use this handler; the function itself is
    region-agnostic and supports ``.HK`` for any future source that needs it.
    """
    frame = params["auto"].frame()
    override = ctx.get("strip_suffix")
    suffix = str(override or REGION_SYMBOL_SUFFIX.get(str(ctx.get("region", "")), "")).upper()
    if not suffix:
        return frame
    symbols = frame["symbol"].astype(str)
    mask = symbols.str.upper().str.endswith(suffix)
    if not mask.any():
        return frame
    out = frame.copy()
    out.loc[mask, "symbol"] = symbols[mask].str.slice(0, -len(suffix))
    return out


@handler(id="darwin_fetcher.loops::loop_index_code", hook="fetch.loop")
def loop_index_code(params: Any, ctx: Any) -> Any:
    """Index universe of the region."""
    return _region_frame(ctx["region"], "index")


@handler(id="darwin_fetcher.loops::loop_global_index_code", hook="fetch.loop")
def loop_global_index_code(params: Any, ctx: Any) -> Any:
    """Global indexes: compiled-in secids (``100.*``) spanning 13 markets."""
    return _region_frame("global", "index")


@handler(id="darwin_fetcher.loops::loop_symbols_from_etf_code", hook="fetch.loop")
def loop_symbols_from_etf_code(params: Any, ctx: Any) -> Any:
    """ETF universe of the region."""
    return _region_frame(ctx["region"], "etf")


@handler(id="darwin_fetcher.loops::loop_tufile_keys", hook="fetch.loop")
def loop_tufile_keys(params: Any, ctx: Any) -> Any:
    """tufile archive keys: no key enumerator exists yet; same auto as before."""
    return params["auto"].frame()


LOOP_HANDLERS = (
    loop_symbols_from_stock_code,
    loop_symbols_from_stock_code_no_bj,
    loop_strip_region_suffix,
    loop_index_code,
    loop_global_index_code,
    loop_symbols_from_etf_code,
    loop_tufile_keys,
)
LOOP_REGISTRY = Registry([spec_from(fn) for fn in LOOP_HANDLERS])
DEFAULT_LOOP = "darwin_fetcher.loops::loop_symbols_from_stock_code"


def resolve_symbols(loop: str, region: str, strip_suffix: str | None = None) -> List[str]:
    """Resolve auto-expanded loop items for one (loop ref, region) pair.

    ``loop`` is any reference accepted by ``darwin_handler.resolve``: a short
    name from :data:`LOOP_REGISTRY`, a full handler ID, or ``module:function``
    for an external handler. An unknown name fails in ``dispatch`` before any
    symbol data is read. The underlying darwin-symbols clients may announce
    themselves on stdout on a cold cache; that noise is swallowed so only item
    codes reach the batch loop consuming stdout.
    """
    ref = str(loop or "").strip() or DEFAULT_LOOP
    params = {"auto": AutoSymbols(region)}
    ctx = {"stage": "fetch", "hook": "fetch.loop", "region": region}
    if strip_suffix:
        ctx["strip_suffix"] = strip_suffix
    with contextlib.redirect_stdout(io.StringIO()):
        items = dispatch(ref, params, ctx, registry=LOOP_REGISTRY)
    if hasattr(items, "columns"):
        return [str(symbol) for symbol in items["symbol"]]
    return [str(symbol) for symbol in items]
