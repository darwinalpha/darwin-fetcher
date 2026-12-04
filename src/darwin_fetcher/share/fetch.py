#src/darwin_fetcher/share/fetch.py
"""Tier-3 Python entry point: fetch one data type (``darwin-fetch``).

Uses darwin-cli for parsing and Actions, then delegates to ``run_fetch()``.
The per-unit wrapper tier invokes this module through the console script or
``python -m darwin_fetcher.share.fetch``.
"""

from __future__ import annotations

import sys
from typing import List, Optional

from darwin_cli import ActionRegistry, CliApp

from .. import config
from ..actions import load_type_params
from ..fetcher import run_fetch
from ._entry import run_cli


def _source_help(names: List[str]) -> str:
    """Render the ``--source`` help from the configured sources.

    Derived rather than hardcoded so adding a source (fetcher.json
    ``sources``) cannot leave the help listing stale.
    """
    if not names:
        return "Data source"
    if len(names) == 1:
        return f"Data source: {names[0]}"
    return f"Data source: {', '.join(names[:-1])}, or {names[-1]}"


def _cli_args() -> dict:
    """Return ``fetcher.cli.cli_args`` with the source help kept in sync."""
    args = {name: dict(spec) for name, spec in config.cli_args().items()}
    if "source" in args:
        args["source"]["help"] = _source_help(config.sources())
    return args


def build_app() -> CliApp:
    """Build the CLI app from the loaded configuration."""
    registry = ActionRegistry()
    registry.register("load_type_params", load_type_params)

    return CliApp.from_config(
        config={
            "cli_args": _cli_args(),
            "constraints": config.cli_constraints(),
        },
        prog="darwin-fetch",
        help="darwin-fetcher: single-task data collection",
        registry=registry,
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Console-script entry point. Returns a fetch-stage exit code."""
    return run_cli(build_app, run_fetch, "fetch", argv)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
