#src/darwin_fetcher/share/fetch.py
"""Tier-3 Python entry point: fetch one data type (``darwin-fetch``).

Uses darwin-cli for parsing and Actions, then delegates to ``run_fetch()``.
The per-unit wrapper tier invokes this module through the console script or
``python -m darwin_fetcher.share.fetch``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from darwin_cli import ActionRegistry, CliApp

from .. import config
from ..actions import load_type_params, print_types
from ..constants import EXIT_CONFIG, EXIT_OK
from ..fetcher import run_fetch
from ..logconfig import configure_business_logging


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
    registry.register("print_types", print_types)

    return CliApp.from_config(
        config={
            "cli_args": _cli_args(),
            "constraints": config.cli_constraints(),
        },
        prog="darwin-fetch",
        help="darwin-fetcher: single-task data collection",
        registry=registry,
    )


def _resolve_root(data: dict) -> Path:
    """Return the run's data root, defaulting to the current directory."""
    return Path(data.get("root") or Path.cwd()).resolve()


def main(argv: Optional[List[str]] = None) -> int:
    """Console-script entry point. Returns a fetch-stage exit code."""
    config.load_config()
    result = build_app().run(argv if argv is not None else sys.argv[1:])

    if result.outcome == "help":
        return EXIT_OK

    # Business logging: leveled + persisted, sharing the shell tier's file
    # (DFX_LOG_FILE) so one batch log carries the wrapper and its Python child.
    # Configured after parsing so the sink can follow --root, and before
    # run_fetch so every diagnostic below lands in it. A failure is non-fatal.
    configure_business_logging(root=_resolve_root(result.data or {}), component="fetch")

    if not result.success:
        return EXIT_CONFIG

    return run_fetch(result.data or {})


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
