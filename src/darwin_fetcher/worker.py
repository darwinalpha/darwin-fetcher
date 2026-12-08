"""Fetcher-side handler for the generic resident worker.

The transport and the request loop belong to darwin-shell
(``darwin_shell.worker_server``); this module only answers the two questions a
``fetch_wrapper.sh`` asks per unit:

* ``resolve`` -> the six-field path line the wrapper used to get from a cold
  ``darwin-fetch --resolve-paths`` call;
* ``fetch``   -> the unit's exit code (the manifest is already on disk).

Both go through the same ``run_fetch`` the CLI uses, so the worker and the
one-shot path cannot drift. The wrapper keeps owning the checkpoint: this
handler never touches ``data/done``.

Payload (pipe separated, empty field = "not given")::

    resolve|source|type|date|symbol|board|start|end|root|overwrite|csv|dryrun
    fetch|source|type|date|symbol|board|start|end|root|overwrite|csv|dryrun

``resolve`` answers with the same TSV shape as the CLI (data_rel, manifest_rel,
date_key, filename, datex, date) and an empty string on failure, which the
wrapper treats as "fall back to a one-shot call".
"""

from __future__ import annotations

import contextlib
import io
from typing import Any, Dict

from . import config, fetcher

_CONFIG_READY = False
_MANAGER = None


def _ensure_config():
    """Load config and the adapter set once per process.

    The manager is the whole point of the worker: it caches one adapter
    instance per (source, key), so the SDK login happens on the first unit and
    every later unit reuses it. Passing ``manager=`` is what keeps that cache
    alive -- a fresh manager per call would silently restore the per-unit login.
    """
    global _CONFIG_READY, _MANAGER
    if not _CONFIG_READY:
        config.load_config()
        _CONFIG_READY = True
    if _MANAGER is None:
        from darwin_collector import AdapterManager

        manager = AdapterManager()
        fetcher._register_adapters(manager)
        _MANAGER = manager
    return _MANAGER


_FIELDS = (
    "source", "type", "date", "symbol", "board-code",
    "start-date", "end-date", "root",
)


def _args_from(fields: list[str]) -> Dict[str, Any]:
    args: Dict[str, Any] = {}
    for name, value in zip(_FIELDS, fields):
        if value:
            args[name] = value
    flags = fields[len(_FIELDS):]
    # Always pass the three booleans, even when false: the CLI includes them
    # in fetch_args, and fetch_params -> manifest["params"] must be identical
    # between the worker and the one-shot path (values are False here, absent
    # there would be a silent audit difference).
    for name, value in zip(("overwrite", "csv", "dry-run"), flags):
        args[name] = value == "1"
    return args


def handle(payload: str) -> str:
    """Serve one request; raise only on programming errors (the server traps)."""
    manager = _ensure_config()
    parts = payload.split("|")
    op = parts[0].strip()
    fields = parts[1:]
    while len(fields) < len(_FIELDS) + 3:
        fields.append("")
    args = _args_from(fields)

    if op == "resolve":
        args["resolve-paths"] = True
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exit_code = fetcher.run_fetch(args, manager=manager)
        if exit_code != 0:
            return ""
        return buffer.getvalue().strip()

    if op == "fetch":
        code = int(fetcher.run_fetch(args, manager=manager))
        # The server counts consecutive "FAIL\t" responses and recycles the
        # process; the client strips the prefix before using the exit code.
        return f"FAIL\t{code}" if code != 0 else str(code)

    raise ValueError(f"fetch worker: unknown op {op!r}")


def shutdown() -> None:
    """Called once when the resident worker exits.

    Closing the shared manager logs out SDK sessions (baostock's logout takes
    ~1.7 s). That cost belongs at worker teardown -- once per batch, not once
    per unit -- and must never fail the worker's exit.
    """
    global _MANAGER
    manager, _MANAGER = _MANAGER, None
    if manager is not None:
        try:
            manager.close()
        except Exception:  # noqa: BLE001 - best-effort teardown
            pass
