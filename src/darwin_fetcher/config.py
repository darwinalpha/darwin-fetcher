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

from .constants import CONFIG_DIR

# Files that declare an in-file ``mount`` and therefore must go through
# add_config(), in dependency order. Per-source files are globbed (below): each
# one mounts its own subtree and imports ../adapter.json itself, so their
# relative order does not matter and adding a source never needs a code edit.
_MOUNTED_FILES = (
    "fetcher.json",
    "adapter.json",
    # Clean stage: global cleaner config, then contracts (clean.d/*.json),
    # then per-source fetch-type -> clean-type mappings (cleaners/{source}.json).
    # Both groups are globbed so adding a contract never needs a code edit
    # (order matters: the "cleaner" root must exist before clean.d submounts
    # onto "cleaner.clean_type").
    "cleaner.json",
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

    if user_config is not None:
        add_config(str(user_config))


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


def setting(path: str, default: Any = None) -> Any:
    """Read a global setting by dotted path."""
    return get_config(path, default)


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
    value = get_config(f"adapter.{source.lower()}.clean.types.{fetch_type}")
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
    config-level concern, not this function's: it is expressed in the adapter
    JSON with darwin-config's ``merge`` directive (``"merge":
    "${this.clean.types.<other>}"``), which expands at load time, so by the
    time we read the tree the inheritance is already materialised. Only
    cross-file reuse (e.g. ``cleaner.clean_type.base`` in another file) cannot
    be written that way -- ``merge`` resolves ``this.`` within one file only --
    which is why ``clean_type_config`` still unions it in code.
    """
    source_field = get_config(f"adapter.{source.lower()}.clean.field") or {}
    per_type = get_config(
        f"adapter.{source.lower()}.clean.types.{fetch_type}"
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


def clean_output_config() -> Dict[str, Any]:
    """Return the clean output layout config (base_dir / done_dir)."""
    value = get_config("cleaner.output") or {}
    return value if isinstance(value, dict) else {}


__all__ = [
    "load_config",
    "type_config",
    "list_types",
    "cli_args",
    "cli_constraints",
    "other_args",
    "sources",
    "setting",
    "auth_config",
    "clean_type_config",
    "list_clean_types",
    "clean_map_for",
    "clean_field_rules",
    "clean_output_config",
]
