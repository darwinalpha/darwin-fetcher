#src/darwin_fetcher/share/select.py
"""Tier-3 Python entry point: select one unit (``darwin-select``).

Mirrors ``share/clean.py``: darwin-cli parses ``selector.cli_args`` from the
loaded config, then delegates to ``run_select()`` which returns a select-stage
exit code. The per-unit wrapper tier invokes this module through the console
script or ``python -m darwin_fetcher.share.select``.
"""

from __future__ import annotations

import sys
from typing import List, Optional

from darwin_cli import ActionRegistry, CliApp

from .. import config
from ..selector import run_select
from ._entry import run_cli


def build_app() -> CliApp:
    """Build the select CLI app from the loaded configuration."""
    return CliApp.from_config(
        config={
            "cli_args": config.setting("selector.cli_args") or {},
        },
        prog="darwin-select",
        help="darwin-fetcher: stage-1 multi-source select of clean outputs",
        registry=ActionRegistry(),
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Console-script entry point. Returns a select-stage exit code."""
    return run_cli(build_app, run_select, "select", argv)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
