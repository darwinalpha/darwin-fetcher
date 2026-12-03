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
  ``DFX_LOG_FILE`` (set/exported by ``scripts/lib/common.sh``) win, and
  darwin-logger's own ``LOG_LEVEL`` / ``LOG_FILE`` are honoured as fallbacks
  when the Python tier runs standalone. Remaining darwin-logger knobs
  (``LOG_JSON``, ``LOG_ROTATE``, ``LOG_STDERR``, ``LOG_SERVICE``, ``LOG_ENV``)
  keep working through ``from_env``.

Pinned format: darwin-logger 0.1.3 renders its *file* sink with a plain
``logging.Formatter`` while its default text format carries the console-only
``%(log_color)s`` / ``%(reset)s`` placeholders. The first file record therefore
raises ``KeyError: 'log_color'`` and the file stays empty. We pass an explicit
placeholder-free format to both sinks; the console line loses ANSI color,
which non-TTY output never had anyway.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

DEFAULT_COMPONENT = "darwin-fetcher"
DEFAULT_LEVEL = "INFO"

# Shared by the console and the file sink. No color placeholders: see the
# module docstring for the darwin-logger 0.1.3 file-sink incompatibility.
TEXT_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


class _LiveStderr:
    """A stream facade that always writes to the *current* ``sys.stderr``.

    darwin-logger's console handler captures the stream object at handler
    creation. When stderr is later replaced (pytest's ``capsys``, CI capture,
    a shell redirection set up after configure), every record would go to the
    stale -- often already closed -- stream, which surfaces as
    ``Logging error: I/O operation on closed file`` and silently drops the
    line. Delegating at write time removes that whole class of noise.

    Deliberately not an ``io`` subclass: the handler only needs
    ``write``/``flush``, and inheriting ``io.TextIOBase`` would drag in
    abstract methods that other capture machinery may probe.
    """

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        flush = getattr(sys.stderr, "flush", None)
        if callable(flush):
            flush()


def _bind_console_to_live_stderr(handlers: Any) -> None:
    """Point darwin-logger's own console handlers at the live ``sys.stderr``.

    ``handlers`` is the exact set darwin-logger just installed: the caller
    diffs ``logging.root.handlers`` around ``configure_logging``. Rebinding
    every root handler would be wrong -- pytest's ``LogCaptureHandler`` is a
    ``StreamHandler`` too and ``caplog`` reads ``handler.stream.getvalue()``.
    File handlers own a real file object and are skipped explicitly.
    """
    for handler in handlers:
        if isinstance(handler, logging.FileHandler):
            continue
        if isinstance(handler, logging.StreamHandler) and getattr(handler, "stream", None) is not None:
            handler.stream = _LiveStderr()  # type: ignore[assignment]


def _first_env(*names: str) -> Optional[str]:
    """Return the first non-empty environment value among ``names``."""
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return None


def resolve_log_file(root: Any = None, component: str = DEFAULT_COMPONENT) -> Optional[str]:
    """Resolve the log-file sink for one Python-tier run.

    Precedence mirrors the shell tier so both tiers agree on the sink:

    1. ``DFX_LOG_FILE`` — the shell tier's shared file, exported by
       ``scripts/lib/common.sh``. When the wrapper owns the run its Python
       child appends to the *batch* log. A present-but-empty value is the
       shell's ``--stderr-only`` signal and means "no file sink".
    2. ``LOG_FILE`` — darwin-logger's own variable, for a standalone run.
    3. ``<root>/logs/<component>.log`` — the standalone default.
    4. ``None`` when no root is known: stderr only.
    """
    if "DFX_LOG_FILE" in os.environ:
        # Explicitly set (even empty) wins: empty == stderr-only, as in bash.
        return os.environ.get("DFX_LOG_FILE") or None
    explicit = _first_env("LOG_FILE")
    if explicit:
        return explicit
    if root is None:
        return None
    return str(Path(root) / "logs" / f"{component}.log")


def configure_business_logging(
    *,
    root: Any = None,
    component: Optional[str] = None,
    level: Optional[str] = None,
    force: bool = True,
) -> Optional[Any]:
    """Install the business-logging setup. Returns the config, or None on failure.

    Args:
        root: data root, used for the default ``logs/<component>.log`` sink.
        component: component name for the default sink path.
        level: explicit level; the environment wins when omitted.
        force: rebuild an existing setup (entry points) versus keep it
            (in-tier calls, which only need *some* console handler to exist).

    ``force=True`` lets the console handler be rebound to the live
    ``sys.stderr``: darwin-logger snapshots the stream when the handler is
    created, so a later redirect (pytest's ``capsys``, CI capture) would
    otherwise leave every record pointing at a closed stream.
    """
    try:
        from darwin_logger import configure_logging
    except Exception:  # noqa: BLE001 - optional at runtime, never fatal
        return None

    name = component or _first_env("DFX_LOG_COMPONENT") or DEFAULT_COMPONENT
    before = set(id(handler) for handler in logging.root.handlers)
    try:
        config = configure_logging(
            level=level or _first_env("DFX_LOG_LEVEL", "LOG_LEVEL") or DEFAULT_LEVEL,
            fmt=TEXT_FORMAT,
            file=resolve_log_file(root, name),
            force=force,
        )
    except Exception:  # noqa: BLE001 - a log sink must not fail the pipeline
        return None
    # Only our own freshly installed handlers are rebound: a blanket pass over
    # logging.root.handlers would also capture pytest's LogCaptureHandler,
    # whose stream is read with getvalue().
    mine = [handler for handler in logging.root.handlers if id(handler) not in before]
    _bind_console_to_live_stderr(mine)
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
    "TEXT_FORMAT",
    "configure_business_logging",
    "ensure_business_logging",
    "get_logger",
    "resolve_log_file",
]
