#src/darwin_fetcher/share/_entry.py
"""Shared plumbing for the console-script entry points.

``darwin-fetch``, ``darwin-clean`` and ``darwin-select`` are the same shape:
load the layered config, let darwin-cli parse/validate, point business logging
at the resolved root, then hand the parsed args to the python tier and return
its exit code. Keeping that order in one place means a new tier (or a change
to the logging seam) cannot drift between the entry points.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from darwin_cli import CliApp

from .. import config
from ..constants import EXIT_CONFIG, EXIT_OK
from ..logconfig import configure_business_logging

__all__ = ["run_cli"]


def _resolve_root(data: Dict[str, Any]) -> Path:
    """Return the run's data root, defaulting to the current directory."""
    return Path(data.get("root") or Path.cwd()).resolve()


def run_cli(
    build_app: Callable[[], CliApp],
    run_unit: Callable[[Dict[str, Any]], int],
    component: str,
    argv: Optional[List[str]] = None,
) -> int:
    """Parse ``argv`` with ``build_app()`` and run one unit through ``run_unit``."""
    config.load_config()
    result = build_app().run(argv if argv is not None else sys.argv[1:])

    if result.outcome == "help":
        return EXIT_OK

    # Business logging: leveled + persisted, sharing the shell tier's file
    # (DFX_LOG_FILE) so one batch log carries the wrapper and its Python child.
    # Configured after parsing so the sink can follow --root, and before the
    # unit runs so every diagnostic below lands in it. A failure is non-fatal.
    configure_business_logging(
        root=_resolve_root(result.data or {}),
        component=component,
        level=config.setting("log.level"),
        log_dir=config.setting("storage.logs"),
    )

    if not result.success:
        return EXIT_CONFIG

    return run_unit(result.data or {})
