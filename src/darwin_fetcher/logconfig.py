"""Business logging for the darwin-fetcher Python tier.

darwin-fetcher is application code: unlike the ``darwin-*`` libraries (which
stay dependency-free on purpose) it keeps a leveled log that is also persisted
to disk. This module is the single seam where darwin-logger is wired into the
two Python entry points (``share/fetch.py``, ``share/clean.py``), so the shell
tier's log and the Python tier's log land in the *same* file.

Contract:

- stdout is never written here. The machine-readable lines (``WRAPPER_RESULT``,
``CLEAN_RESULT``, the ``--resolve-paths`` TSV, ``--list-types``) stay the only
  thing the outer shell parses; a stray byte on stdout would corrupt them.
- a logging failure never changes the exit-code protocol: every failure is
  swallowed and the tier degrades to the stdlib last-resort handler, which
  still surfaces ERROR/WARNING on the *current* ``sys.stderr`` (exactly the
  pre-existing ``FAIL fetch:`` behaviour).
- the environment vocabulary mirrors the shell tier: ``DFX_LOG_LEVEL`` and
  ``DFX_LOG_FILE`` (set/exported by ``scripts/lib/common.sh``) win, and the
  default sink lives under ``DFX_RUN_DIR/logs`` (``<project>/run/logs``);
  darwin-logger's own ``LOG_LEVEL`` / ``LOG_FILE`` are honoured as fallbacks
  when the Python tier runs standalone. Remaining darwin-logger knobs
  (``LOG_JSON``, ``LOG_ROTATE``, ``LOG_STDERR``, ``LOG_SERVICE``, ``LOG_ENV``)
  keep working through ``from_env``.

No format is pinned here: darwin-logger's own default format works for both
sinks (the file sink expands the colour placeholders to empty strings) and
its console handler already follows the current ``sys.stderr`` at write time.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

DEFAULT_COMPONENT = "darwin-fetcher"
DEFAULT_LEVEL = "INFO"


def _first_env(*names: str) -> Optional[str]:
    """Return the first non-empty environment value among ``names``."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def resolve_log_file(
    root: Any = None,
    component: str = DEFAULT_COMPONENT,
    log_dir: Any = None,
) -> Optional[str]:
    """Resolve the log-file sink for one Python-tier run.

    Precedence:

    1. ``DFX_LOG_FILE`` — the shell tier's shared file, exported by
       ``scripts/lib/common.sh``. A present-but-empty value means no file sink.
    2. ``LOG_FILE`` — darwin-logger's own variable, for a standalone run.
    3. ``log_dir/<component>.log`` — the app-level default from
       ``app.storage.logs``; relative paths are resolved against ``root``.
    4. ``$DFX_RUN_DIR/logs/<component>.log`` — legacy runtime seam when the
       config is unavailable (e.g. a bare library call).
    5. ``None`` — stderr only.
    """
    if "DFX_LOG_FILE" in os.environ:
        # Explicitly set (even empty) wins: empty == stderr-only, as in bash.
        return os.environ.get("DFX_LOG_FILE") or None
    explicit = _first_env("LOG_FILE")
    if explicit:
        return explicit
    if log_dir:
        base = Path(str(log_dir))
        if not base.is_absolute() and root is not None:
            base = Path(root) / base
        return str(base / f"{component}.log")
    run_dir = _first_env("DFX_RUN_DIR")
    if run_dir:
        return str(Path(run_dir) / "logs" / f"{component}.log")
    return None


def configure_business_logging(
    *,
    root: Any = None,
    component: Optional[str] = None,
    level: Optional[str] = None,
    log_dir: Any = None,
    force: bool = True,
) -> Optional[Any]:
    """Install the business-logging setup. Returns the config, or None on failure.

    Args:
        root: data root, used as the fallback for ``run/logs/<component>.log``
            when neither DFX_LOG_FILE nor DFX_RUN_DIR is set.
        component: component name for the default sink path.
        level: explicit level; the environment wins when omitted.
        force: rebuild an existing setup (entry points) versus keep it
            (in-tier calls, which only need *some* console handler to exist).

    ``force=True`` rebuilds the setup, which is what the entry points want:
    they know the resolved root and therefore the file sink.
    """
    try:
        from darwin_logger import configure_logging
    except Exception:  # noqa: BLE001 - optional at runtime, never fatal
        return None

    name = component or _first_env("DFX_LOG_COMPONENT") or DEFAULT_COMPONENT
    try:
        config = configure_logging(
            level=level or _first_env("DFX_LOG_LEVEL", "LOG_LEVEL") or DEFAULT_LEVEL,
            file=resolve_log_file(root, name, log_dir),
            force=force,
        )
    except Exception:  # noqa: BLE001 - a log sink must not fail the pipeline
        return None
    return config


def ensure_business_logging(component: Optional[str] = None) -> None:
    """Configure logging unless something already owns the root logger.

    Called at the top of ``run_fetch`` / ``run_clean`` so a direct call -- a
    unit test, a library embedder, ``python -m darwin_fetcher.fetcher`` -- still
    gets a console handler bound to the live stderr. Without this the
    diagnostics would vanish: pytest attaches its own root handler, and
    stdlib's ``lastResort`` stream is only consulted when *no* handler exists.

    No ``root`` is passed on purpose: the default file sink belongs to the
    entry point, which knows the resolved ``--root``. Inside the shell pipeline
    ``DFX_LOG_FILE`` is already exported, so this still picks up the shared
    batch log through the environment, and a bare library call stays
    filesystem-free.
    """
    if _owns_root():
        return
    configure_business_logging(component=component, force=False)


def _owns_root() -> bool:
    """Whether darwin-logger already holds a root setup in this process."""
    try:
        from darwin_logger import is_configured
    except Exception:  # noqa: BLE001 - optional at runtime, never fatal
        return False
    try:
        return bool(is_configured())
    except Exception:  # noqa: BLE001
        return False


def get_logger(name: str) -> logging.Logger:
    """Return a stdlib logger via darwin-logger, degrading to ``logging``.

    The orchestration tier (``fetcher`` / ``cleaner``) imports this instead of
    darwin-logger directly, so the dependency stays behind one seam.
    """
    try:
        from darwin_logger import get_logger as _get_logger
    except Exception:  # noqa: BLE001 - optional at runtime, never fatal
        return logging.getLogger(name)
    return _get_logger(name)


__all__ = [
    "DEFAULT_COMPONENT",
    "DEFAULT_LEVEL",
    "configure_business_logging",
    "ensure_business_logging",
    "get_logger",
    "resolve_log_file",
]
