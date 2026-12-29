#src/darwin_fetcher/config.py
"""Configuration bootstrap for darwin-fetcher.

Wraps ``darwin-config`` with the load order required by its DSL:

1. ``init_config(files=[app.json])`` for global settings (mount="");
2. ``add_config(...)`` for every file that declares an in-file ``mount``.

Using ``init_config(files=[...])`` for all files would silently ignore in-file
``mount`` directives, so the two-step order is mandatory (verified empirically).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from darwin_config import add_config, get_config, init_config
from darwin_handler import UnknownHandlerError, resolve

from .constants import CONFIG_DIR
from .errors import ConfigError
from .loops import LOOP_REGISTRY

# Files that declare an in-file ``mount`` and therefore must go through
# add_config(), in dependency order. Per-source files are globbed (below): each
# one mounts its own subtree and imports ../adapter.json itself, so their
# relative order does not matter and adding a source never needs a code edit.
_MOUNTED_FILES = (
    "fetcher.json",
    "adapter.json",
    # Clean stage: global cleaner config, then contracts (clean.d/*.json),
    # then per-source fetch-type -> clean-type mappings (cleaners/{source}.json,
    # mounted at "cleaner.{source}"). Both groups are globbed so adding a
    # contract never needs a code edit (order matters: the "cleaner" root must
    # exist before submounts onto "cleaner.clean_type" / "cleaner.{source}").
    "cleaner.json",
    # Select stage (stage 1 multi-source merge): global settings only. The
    # derive-stage contracts live in derive.d/ and are NOT mounted here --
    # they are globbed after clean.d so the derive stage can read them.
    "selector.json",
)


def load_config(
    *,
    user_config: Optional[Path] = None,
    config_dir: Optional[Path] = None,
) -> None:
    """Initialize the global configuration system.

    Args:
        user_config: optional user override JSON file, loaded last so its values
            win over package defaults.
        config_dir: override the package config directory (used by tests).
    """
    base = Path(config_dir) if config_dir is not None else CONFIG_DIR
    # darwin-config's path expansion expects str, not pathlib.Path.
    init_config(files=[str(base / "app.json")])

    for relative in _MOUNTED_FILES:
        add_config(str(base / relative))

    for path in sorted((base / "adapters").glob("*.json")):
        add_config(str(path))
    for path in sorted((base / "clean.d").glob("*.json")):
        add_config(str(path))
    for path in sorted((base / "cleaners").glob("*.json")):
        add_config(str(path))
    # Derive stage contracts. Each file declares its own mount: stk_base.json
    # mounts "selector.select_base", the per-type files mount
    # "selector.select_type" and import ./stk_base.json, so sorted glob order
    # (base < close < ...) satisfies the import dependency.
    for path in sorted((base / "derive.d").glob("*.json")):
        add_config(str(path))

    if user_config is not None:
        add_config(str(user_config))

    validate_loop_names()


def validate_loop_names() -> None:
    """Reject adapter types whose configured ``loop`` names an unknown handler.

    Short names and ``namespace::name`` IDs are resolved against the
    ``darwin-handler`` loop registry at config load time. ``module:function``
    references stay lazy and are resolved when the loop is expanded, so loading
    config never imports heavy extension modules.
    """
    known = ", ".join(
        spec.id.rsplit("::", 1)[-1] for spec in LOOP_REGISTRY
    )
    for source in sources():
        for fetch_type in list_types(source):
            cfg = type_config(source, fetch_type)
            loop = str(cfg.get("loop") or "").strip()
            if not loop or (":" in loop and "::" not in loop):
                continue
            try:
                resolve(loop, LOOP_REGISTRY)
            except UnknownHandlerError as exc:
                raise ConfigError(
                    f"Unknown loop handler {loop!r} on {source}/{fetch_type}; "
                    f"known: {known} (or leave loop empty for auto)"
                ) from exc


def type_config(source: str, fetch_type: str) -> Dict[str, Any]:
    """Return the merged configuration for one (source, type) pair."""
    value = get_config(f"adapter.{source.lower()}.fetch.types.{fetch_type}")
    if not isinstance(value, dict):
        return {}
    return value


def list_types(source: str) -> List[str]:
    """Return all configured type names for a source."""
    value = get_config(f"adapter.{source.lower()}.fetch.types") or {}
    return sorted(value) if isinstance(value, dict) else []


def cli_args() -> Dict[str, Any]:
    """Return the CLI parameter definitions."""
    value = get_config("fetcher.cli.cli_args") or {}
    return value if isinstance(value, dict) else {}


def cli_constraints() -> List[Dict[str, Any]]:
    """Return cross-parameter constraints for the CLI."""
    value = get_config("fetcher.cli.constraints") or []
    return value if isinstance(value, list) else []


def other_args() -> Dict[str, Any]:
    """Return type-specific parameter definitions injected by --type."""
    value = get_config("fetcher.cli.other_args") or {}
    return value if isinstance(value, dict) else {}


def sources() -> List[str]:
    """Return the configured source names."""
    value = get_config("fetcher.sources") or []
    return value if isinstance(value, list) else []


def source_enabled(source: str) -> bool:
    """Return whether a source participates in unfiltered batch expansion.

    Opt-in sources declare ``enabled: false`` at source level. The batch layer
    still activates them when the caller names the source explicitly; a plain
    CLI call always carries ``--source`` and is therefore unaffected.
    """
    value = get_config(f"adapter.{source.lower()}.enabled")
    return True if value is None else bool(value)


def setting(path: str, default: Any = None) -> Any:
    """Read a global setting by dotted path."""
    return get_config(path, default)


#: Throttling/retry knobs, in seconds (except ``max_retries``, which counts
#: attempts after the first one; ``retry_backoff`` multiplies the delay).
#: ``interval`` spaces consecutive fetch UNITS of one source (applied by
#: fetcher.run_fetch, overridable by CLI --sleep); ``page_interval`` spaces
#: SDK calls WITHIN one unit (pagination, mapped to RateLimitPolicy.interval_ms).
_RATE_LIMIT_KEYS = (
    "interval",
    "page_interval",
    "max_retries",
    "retry_interval",
    "retry_backoff",
)

#: Library-compatible fallback (matches darwin-collector's RetryPolicy /
#: RateLimitPolicy defaults) so an unconfigured source behaves as before.
_RATE_LIMIT_FALLBACK: Dict[str, Any] = {
    "interval": 0.0,
    "page_interval": 0.0,
    "max_retries": 3,
    "retry_interval": 0.5,
    "retry_backoff": 2.0,
}


def rate_limit(source: str, type_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Resolve one fetch unit's throttling and retry settings.

    Resolution is **per key**, with four levels (mirroring old-fetch's
    ``resolve_rate_limit``):

        1. type   ``adapter.<source>.fetch.types.<type>.rate_limit.<key>``
        2. source ``adapter.<source>.fetch.rate_limit.<key>``
        3. common ``adapter.fetch.rate_limit.<key>``
        4. fallback (this module)

    Per-key matters: the per-source files replace the whole ``rate_limit``
    block rather than deep-merging it, so resolving block-by-block would drop a
    source's ``max_retries`` the moment one type sets only ``interval``.

    逐字段回落（type → source → 通用 → 兜底）。按"整块"回落会丢字段：源配置是
    整块替换而不是深合并，某个 type 只写了 interval 就会把源的 max_retries 冲掉。
    """
    type_block = (type_config or {}).get("rate_limit") or {}
    if not isinstance(type_block, dict):
        type_block = {}
    source_block = get_config(f"adapter.{source.lower()}.fetch.rate_limit") or {}
    if not isinstance(source_block, dict):
        source_block = {}
    common_block = get_config("adapter.fetch.rate_limit") or {}
    if not isinstance(common_block, dict):
        common_block = {}

    resolved: Dict[str, Any] = {}
    for key in _RATE_LIMIT_KEYS:
        value: Any = None
        for block in (type_block, source_block, common_block):
            if key in block and block[key] is not None:
                value = block[key]
                break
        if value is None:
            value = _RATE_LIMIT_FALLBACK[key]
        try:
            resolved[key] = (
                int(value) if key == "max_retries" else float(value)
            )
        except (TypeError, ValueError):
            resolved[key] = _RATE_LIMIT_FALLBACK[key]
    return resolved


def suspicious_empty_exempt() -> frozenset[str]:
    """``source/type`` pairs whose 0-row result is an expected event/history gap.

    Event-driven types (suspensions, adjustments, fundamentals, valuations,
    profile) and history-range types legitimately return no rows when nothing
    happened in the window. They log at INFO and do not write the batch's
    SUSPICIOUS-EMPTY marker, so readiness alerts stay focused on current-day
    market data.
    """
    items = setting("fetcher.suspicious_empty_exempt", []) or []
    return frozenset(str(x) for x in items if isinstance(x, str))


def auth_config(source: str) -> Dict[str, Any]:
    """Return the auth declaration for a source (empty dict if none)."""
    value = get_config(f"adapter.{source.lower()}.auth") or {}
    return value if isinstance(value, dict) else {}


def clean_type_config(clean_type: str) -> Dict[str, Any]:
    """Return the merged contract for one clean type (empty dict if none).

    Mirrors old-fetch's application-side merge: the shared ``base`` contract
    (fields/types) is unioned under the type's own declarations, so a clean.d
    file only overrides what differs from ``stk_base``.
    """
    value = get_config(f"cleaner.clean_type.{clean_type}")
    if not isinstance(value, dict):
        return {}
    base = get_config("cleaner.clean_type.base")
    if clean_type != "base" and isinstance(base, dict):
        merged = dict(base)
        for key in ("fields", "types"):
            combined = dict(base.get(key) or {})
            combined.update(value.get(key) or {})
            merged[key] = combined
        for key, val in value.items():
            if key not in ("fields", "types"):
                merged[key] = val
        return merged
    return value


def list_clean_types() -> List[str]:
    """Return all configured clean type names (excluding the shared base)."""
    value = get_config("cleaner.clean_type") or {}
    if not isinstance(value, dict):
        return []
    return sorted(
        name
        for name, cfg in value.items()
        if name != "base" and isinstance(cfg, dict)
    )


def clean_map_for(source: str, fetch_type: str) -> List[str]:
    """Return the clean types mapped from one (source, fetch type) pair.

    The mapping value is either a bare list of clean type names or a dict
    with an ``outputs`` key (plus optional per-type ``mapping``/``transform``
    overrides). Empty list means the fetch type has no cleaning declared.
    """
    value = get_config(f"cleaner.{source.lower()}.clean.types.{fetch_type}")
    if isinstance(value, list):
        return [str(name) for name in value]
    if isinstance(value, dict):
        outputs = value.get("outputs") or []
        return [str(name) for name in outputs]
    return []


def clean_field_rules(source: str, fetch_type: str) -> Dict[str, Any]:
    """Return the merged ``clean.field`` rules for one (source, fetch type).

    ``mapping`` renames raw columns to contract names; ``transform`` applies
    factors/actions; ``value_map`` remaps column values; ``filter`` declares
    row-fork groups (regex -> output subsets); ``json_extract`` pulls fields
    out of JSON columns; ``context`` declares unit-derived columns
    (``target column -> fetch done record field``) for types whose raw frames
    carry identifiers in the unit path rather than in data columns. The values
    are passed to source-specific clean middleware (``darwin_fetcher.middlewares``),
    which fills them at engine order=16; they are not fake transforms here.
    ``context`` is only for values that *come from the fetch unit*: a constant
    column belongs in ``transform`` (``{"<column>": {"value": ...}}``), and
    ``source`` is reserved by the middleware tier (it carries the source name),
    so it can never be used as a context column.
    Per-type overrides in ``clean.types.<ft>`` (merged dicts) take precedence
    over the source defaults. Reusing another type's raw declaration is a
    config-level concern, not this function's: it is expressed in the cleaner
    JSON with darwin-config's ``merge`` directive (``"merge":
    "${this.clean.types.<other>}"``), which expands at load time, so by the
    time we read the tree the inheritance is already materialised. Only
    cross-file reuse (e.g. ``cleaner.clean_type.base`` in another file) cannot
    be written that way -- ``merge`` resolves ``this.`` within one file only --
    which is why ``clean_type_config`` still unions it in code.
    """
    source_field = get_config(f"cleaner.{source.lower()}.clean.field") or {}
    per_type = get_config(
        f"cleaner.{source.lower()}.clean.types.{fetch_type}"
    ) or {}

    merged: Dict[str, Any] = {}
    for key in (
        "mapping",
        "transform",
        "value_map",
        "filter",
        "json_extract",
        "context",
    ):
        base = dict(source_field.get(key) or {}) if isinstance(source_field, dict) else {}
        if isinstance(per_type, dict):
            override = per_type.get(key)
            if isinstance(override, dict):
                base.update(override)
        merged[key] = base
    return merged


def clean_symbol_suffix(source: str, fetch_type: str) -> str:
    """Suffix restored on ``symbol`` at clean time for one fetch type.

    US fetch loops strip ``.US`` because FinzData / Massive / yfinance expect
    bare tickers; clean outputs keep the canonical ``darwin-symbols`` key
    format (``A.US``). Declared per type as
    ``cleaner.<source>.clean.types.<fetch_type>.symbol_suffix``.
    """
    value = get_config(
        f"cleaner.{str(source).lower()}.clean.types.{fetch_type}.symbol_suffix"
    )
    return str(value or "")


def clean_storage_config() -> Dict[str, Any]:
    """Return the clean storage layout config (base_dir / done_dir)."""
    value = get_config("cleaner.storage") or {}
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------- select


def select_storage_config() -> Dict[str, Any]:
    """Return the select storage layout (base_dir / done_dir / cache_dir)."""
    value = get_config("selector.storage") or {}
    return value if isinstance(value, dict) else {}


def select_arbitration_config() -> Dict[str, Any]:
    """Return the cross-source arbitration block from ``selector.json``."""
    value = get_config("selector.arbitration") or {}
    return value if isinstance(value, dict) else {}


def _select_number(path: str, cast: Any) -> Optional[Any]:
    """Read one optional numeric arbitration knob, rejecting bad values loudly."""
    value = get_config(path)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{path} must be a number, got {value!r}")
    try:
        return cast(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{path} must be a number, got {value!r}") from exc


def select_source_priority() -> List[str]:
    """Return the configured cross-source priority order (a weight ladder)."""
    value = select_arbitration_config().get("source_priority") or []
    return [str(name) for name in value] if isinstance(value, list) else []


def select_source_weights() -> Dict[str, float]:
    """Return per-source weight overrides (empty means every source is 1.0).

    darwin-merger ranks candidate value groups by independent-lineage support
    and effective weight; a source's default weight is the frame weight.
    """
    value = select_arbitration_config().get("weights") or {}
    if not isinstance(value, dict):
        return {}
    weights: Dict[str, float] = {}
    for name, raw in value.items():
        try:
            weights[str(name)] = float(raw)
        except (TypeError, ValueError):
            continue
    return weights


def select_tolerance() -> Dict[str, float]:
    """Return the value-equality tolerance (abs / rel) for merge arbitration."""
    value = select_arbitration_config().get("tolerance") or {}
    if not isinstance(value, dict):
        return {}
    tolerance: Dict[str, float] = {}
    for key in ("abs", "rel"):
        if key in value:
            try:
                tolerance[key] = float(value[key])
            except (TypeError, ValueError):
                continue
    return tolerance


def select_on_conflict() -> str:
    """Return the darwin-merger conflict strategy name (empty means default)."""
    value = select_arbitration_config().get("on_conflict")
    return str(value) if value is not None else ""


def select_intra_penalty() -> Optional[float]:
    """Return the effective-weight factor applied to intra-source conflicts."""
    return _select_number("selector.arbitration.intra_penalty", float)


def select_min_lineages_for_consensus() -> Optional[int]:
    """Return the minimum independent lineages for a ``high`` confidence cell."""
    raw = get_config("selector.arbitration.min_lineages_for_consensus")
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or (
        isinstance(raw, float) and not raw.is_integer()
    ):
        raise ConfigError(
            "selector.arbitration.min_lineages_for_consensus must be an integer, "
            f"got {raw!r}"
        )
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            "selector.arbitration.min_lineages_for_consensus must be an integer, "
            f"got {raw!r}"
        ) from exc


def select_excluded_clean_types() -> List[str]:
    """Return clean types the select stage refuses (not consumed by trade date)."""
    value = get_config("selector.filters.exclude_clean_types") or []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return [str(name) for name in value] if isinstance(value, list) else []


def list_derive_types() -> List[str]:
    """Return the derive-stage contract names (derive.d), excluding the base.

    A derive type is declared under ``selector.select_type`` (the per-type
    files mount there and import ./stk_base.json). Only entries that carry
    ``depends_on`` are real derived types; the shared base has none and is
    not listed.
    """
    value = get_config("selector.select_type") or {}
    if not isinstance(value, dict):
        return []
    names = []
    for name, cfg in value.items():
        if not isinstance(cfg, dict):
            continue
        if cfg.get("depends_on"):
            names.append(name)
    return sorted(names)


def derive_contract(clean_type: str) -> Dict[str, Any]:
    """Return the derive-stage contract for one clean type (empty dict if none).

    The merged view under ``selector.select_type.<ct>`` already includes the
    shared base (import ./stk_base.json) so ``depends_on``/``output``/``sort``/
    ``fields`` are the union the derive engine consumes. Defaults that live on
    the base (first_row_policy / on_prev_missing / meta / exchange) are filled
    from ``selector.select_base`` when the type omits them.
    """
    cfg = get_config(f"selector.select_type.{clean_type}")
    if not isinstance(cfg, dict):
        return {}
    base = get_config("selector.select_base")
    if isinstance(base, dict):
        merged = dict(base)
        for key, val in cfg.items():
            if key in ("fields", "types"):
                combined = dict(merged.get(key) or {})
                combined.update(val or {})
                merged[key] = combined
            else:
                merged[key] = val
        return merged
    return cfg


def select_contract(clean_type: str) -> Dict[str, Any]:
    """Return the select contract view for one clean type.

    Stage 1 consumes a clean contract only: the row key is the clean
    contract's ``sort`` (its keys are the row identity columns) and the value
    columns are its ``output``. The derive-stage declaration
    (``selector.select_type.<ct>``) is intentionally not read here -- the
    derive config is mounted by the derive stage, not the select stage.
    """
    return clean_type_config(clean_type)


def list_select_types() -> List[str]:
    """Return clean types select can run (i.e. every clean type but the excluded)."""
    return list_clean_types()


__all__ = [
    "load_config",
    "validate_loop_names",
    "type_config",
    "list_types",
    "cli_args",
    "cli_constraints",
    "other_args",
    "sources",
    "source_enabled",
    "setting",
    "auth_config",
    "clean_type_config",
    "list_clean_types",
    "clean_map_for",
    "clean_field_rules",
    "clean_symbol_suffix",
    "clean_storage_config",
    "select_storage_config",
    "select_arbitration_config",
    "select_source_priority",
    "select_source_weights",
    "select_tolerance",
    "select_on_conflict",
    "select_intra_penalty",
    "select_min_lineages_for_consensus",
    "select_excluded_clean_types",
    "select_contract",
    "list_select_types",
    "list_derive_types",
    "derive_contract",
]
