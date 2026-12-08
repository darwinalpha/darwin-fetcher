"""Stage handlers (clean / select / derive) for the generic resident worker.

``darwin_fetcher.worker`` serves the fetch stage; this module serves the three
downstream Python stages (``clean`` and ``select``/``derive``) on top of the
same ``darwin_shell.worker_server`` transport.

Why a separate module from ``worker.py``:
fetch's worker imports ``darwin_collector`` and holds an ``AdapterManager``
with SDK login state, whereas clean / select / derive never touch data-source
SDKs and instead share heavy ``pandas`` / ``darwin-cleaner`` / ``darwin-merger``
imports. Keeping them separate lets a clean/select/derive worker boot without
``darwin_collector`` overhead and keeps each stage's payload contract explicit.

Payload protocol (pipe separated, empty field = "not given")::

    clean|<fetch_done>|<root>|<overwrite>|<csv>|<dry_run>|<clean_type>
    select|<clean_type>|<date>|<root>|<overwrite>|<dry_run>|<no_equiv>|<stage>

``clean`` and ``select`` (which also handles ``derive`` via ``run_select``)
capture stdout so the wrapper still receives the ``CLEAN_RESULT`` /
``SELECT_RESULT`` machine line, and return::

    <code>\t<stdout_line_or_empty>
    FAIL\t<code>\t<stdout_line_or_empty>   (when code != 0)

``worker_server`` triggers consecutive-failure recycling on the ``FAIL\t``
prefix; the wrapper strips ``FAIL\t`` and splits on the first tab into
``exit_code`` and ``result_line``.
"""

from __future__ import annotations

import contextlib
import io
from typing import Any, Dict

from . import cleaner, config, selector
from .constants import EXIT_EXISTS, EXIT_OK, EXIT_SKIP

_CONFIG_READY = False

# Exit codes that represent normal business outcomes (not worker failures),
# so they must NOT trip the worker_server consecutive-failure breaker.
_NON_FAILURE_CODES = frozenset({EXIT_OK, EXIT_SKIP, EXIT_EXISTS})


def _ensure_config() -> None:
    """Load layered config once per resident worker process."""
    global _CONFIG_READY
    if not _CONFIG_READY:
        config.load_config()
        _CONFIG_READY = True


def _format_response(code: int, stdout_text: str) -> str:
    """Encode (exit_code, stdout) with the server's FAIL\\t breaker prefix."""
    line = stdout_text.strip()
    if code not in _NON_FAILURE_CODES:
        return f"FAIL\t{code}\t{line}"
    return f"{code}\t{line}"


def _clean_args_from(fields: list[str]) -> Dict[str, Any]:
    while len(fields) < 6:
        fields.append("")
    fetch_done, root, overwrite, csv_flag, dry_run, clean_type = fields[:6]
    args: Dict[str, Any] = {
        "overwrite": overwrite == "1",
        "csv": csv_flag == "1",
        "check": dry_run == "1",
    }
    if fetch_done:
        args["fetch-done"] = fetch_done
    if root:
        args["root"] = root
    if clean_type:
        args["clean-type"] = clean_type
    return args


def _select_args_from(fields: list[str]) -> Dict[str, Any]:
    while len(fields) < 7:
        fields.append("")
    clean_type, date_str, root, overwrite, dry_run, no_equiv, stage = fields[:7]
    args: Dict[str, Any] = {
        "overwrite": overwrite == "1",
        "check": dry_run == "1",
        "no-equivalence-check": no_equiv == "1",
    }
    if clean_type:
        args["clean-type"] = clean_type
    if date_str:
        args["date"] = date_str
    if root:
        args["root"] = root
    if stage:
        args["stage"] = int(stage)
    return args


def handle_clean(payload: str) -> str:
    """Serve one clean request through ``cleaner.run_clean``."""
    _ensure_config()
    parts = payload.split("|")
    op = parts[0].strip()
    if op != "clean":
        raise ValueError(f"clean worker: unknown op {op!r}")
    args = _clean_args_from(parts[1:])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = int(cleaner.run_clean(args))
    return _format_response(code, buffer.getvalue())


def handle_select(payload: str) -> str:
    """Serve one select/derive request through ``selector.run_select``."""
    _ensure_config()
    parts = payload.split("|")
    op = parts[0].strip()
    if op not in ("select", "derive"):
        raise ValueError(f"select worker: unknown op {op!r}")
    args = _select_args_from(parts[1:])
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = int(selector.run_select(args))
    return _format_response(code, buffer.getvalue())


def handle(payload: str) -> str:
    """Unified dispatcher for clean / select / derive stage requests."""
    op = payload.split("|", 1)[0].strip()
    if op == "clean":
        return handle_clean(payload)
    if op in ("select", "derive"):
        return handle_select(payload)
    raise ValueError(f"stage worker: unknown op {op!r}")
