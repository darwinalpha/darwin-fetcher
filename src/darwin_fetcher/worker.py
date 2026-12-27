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

    resolve|source|type|date|symbol|board|start|end|root|overwrite|csv|dryrun|marker|sleep
    fetch|source|type|date|symbol|board|start|end|root|overwrite|csv|dryrun|marker|sleep

``marker`` (13th field) is populated only for ``fetch``; it carries the
per-unit ``DFX_SUSPICIOUS_EMPTY_MARKER`` path, which cannot be inherited from
the wrapper's environment because this handler runs in a resident process.
``sleep`` (14th field, optional) carries an explicit --sleep override in
seconds; when empty, run_fetch resolves rate_limit.interval from config.
Both trailing fields are optional so older 12-field callers stay compatible.

``resolve`` answers with the same TSV shape as the CLI (data_rel, manifest_rel,
date_key, filename, datex, date) and an empty string on failure, which the
wrapper treats as "fall back to a one-shot call".
"""

from __future__ import annotations

import contextlib
import io
import os
from typing import Any, Dict, Iterator

from . import config, fetcher
from .constants import EXIT_CONFIG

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


@contextlib.contextmanager
def _marker_env(marker: str) -> Iterator[None]:
    """Expose the per-unit empty marker to run_fetch, then restore the env."""
    key = "DFX_SUSPICIOUS_EMPTY_MARKER"
    previous = os.environ.get(key)
    if marker:
        os.environ[key] = marker
    else:
        os.environ.pop(key, None)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def handle(payload: str) -> str:
    """Serve one request; raise only on programming errors (the server traps)."""
    manager = _ensure_config()
    parts = payload.split("|")
    op = parts[0].strip()
    fields = parts[1:]
    while len(fields) < len(_FIELDS) + 4:
        fields.append("")
    args = _args_from(fields)
    marker = fields[len(_FIELDS) + 3].strip()
    sleep_value = (
        fields[len(_FIELDS) + 4].strip()
        if len(fields) > len(_FIELDS) + 4 else ""
    )
    if sleep_value:
        try:
            args["sleep"] = float(sleep_value)
        except ValueError:
            return str(EXIT_CONFIG)

    if op == "resolve":
        args["resolve-paths"] = True
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            exit_code = fetcher.run_fetch(args, manager=manager)
        if exit_code != 0:
            return ""
        return buffer.getvalue().strip()

    if op == "fetch":
        with _marker_env(marker):
            code = int(fetcher.run_fetch(args, manager=manager))
        # Plain exit code: the server's --fail-codes decides which codes count
        # as failures for its breaker, so no handler-side prefix is needed.
        return str(code)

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
