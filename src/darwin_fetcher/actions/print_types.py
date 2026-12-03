#src/darwin_fetcher/actions/print_types.py
"""Action: list configured fetch types for a source."""

from __future__ import annotations

from typing import Any, Dict

from darwin_cli import ActionResult, ParamInfo

from ..config import list_types, type_config


def print_types(value: Any, current_args: Dict[str, ParamInfo]) -> ActionResult:
    """Print a human-readable table of types when --list-types is set.

    Machine-readable rows for the future shell tier are intentionally deferred
    to the fetch_wrapper.sh phase.
    """
    if value is not True:
        return ActionResult()

    source_info = current_args.get("source")
    source = source_info.value if source_info is not None else None
    if not source:
        return ActionResult()

    names = list_types(str(source))
    print(f"# source: {source}")
    for name in names:
        config = type_config(str(source), name)
        help_text = config.get("help", "") if config else ""
        print(f"{name}\t{help_text}")
    return ActionResult()


__all__ = ["print_types"]
