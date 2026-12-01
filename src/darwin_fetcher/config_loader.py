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
# add_config(), in dependency order.
_MOUNTED_FILES = (
    "fetcher.json",
    "adapter.json",
    "adapters/baostock.json",
    "adapters/tushare.json",
    "adapters/ohlcvault.json",
    "adapters/tickflow.json",
    "adapters/massive.json",
    "adapters/finzdata.json",
    "adapters/yfinance.json",
    "adapters/ftshare.json",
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
]
