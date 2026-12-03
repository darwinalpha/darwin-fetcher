#src/darwin_fetcher/share/clean.py
"""Tier-3 Python entry point: clean one unit (``darwin-clean``).

Mirrors ``share/fetch.py``: darwin-cli parses ``cleaner.cli_args`` from the
loaded config, then delegates to ``run_clean()`` which returns a clean-stage
exit code. The per-unit wrapper tier invokes this module through the console
script or ``python -m darwin_fetcher.share.clean``.
"""

from __future__ import annotations

import sys
from typing import List, Optional

from darwin_cli import ActionRegistry, CliApp

from .. import config
from ..constants import EXIT_CONFIG, EXIT_OK
from ..cleaner import run_clean


def build_app() -> CliApp:
    """Build the clean CLI app from the loaded configuration."""
    return CliApp.from_config(
        config={
            "cli_args": config.setting("cleaner.cli_args") or {},
        },
        prog="darwin-clean",
        help="darwin-fetcher: single-unit cleaning of fetch done outputs",
        registry=ActionRegistry(),
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Console-script entry point. Returns a clean-stage exit code."""
    config.load_config()
    result = build_app().run(argv if argv is not None else sys.argv[1:])

    if result.outcome == "help":
        return EXIT_OK
    if not result.success:
        return EXIT_CONFIG

    return run_clean(result.data or {})


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
