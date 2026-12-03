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
from ..actions import load_type_params, print_types
from ..constants import EXIT_CONFIG, EXIT_OK
from ..fetcher import run_fetch


def build_app() -> CliApp:
    """Build the CLI app from the loaded configuration."""
    registry = ActionRegistry()
    registry.register("load_type_params", load_type_params)
    registry.register("print_types", print_types)

    return CliApp.from_config(
        config={
            "cli_args": config.cli_args(),
            "constraints": config.cli_constraints(),
        },
        prog="darwin-fetch",
        help="darwin-fetcher: single-task data collection",
        registry=registry,
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Console-script entry point. Returns a fetch-stage exit code."""
    config.load_config()
    result = build_app().run(argv if argv is not None else sys.argv[1:])

    if result.outcome == "help":
        return EXIT_OK
    if not result.success:
        return EXIT_CONFIG

    return run_fetch(result.data or {})


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
