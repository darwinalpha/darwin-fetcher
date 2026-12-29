#src/darwin_fetcher/fetcher.py
"""Fetch orchestration: config -> request -> collect -> write -> exit code.

Stateless by design: checkpoint (done-tier) decisions belong to the shell
wrapper, which derives them from the exit code plus the manifest. This module
never reads or writes ``data/done``.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from . import config
from .constants import (
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_SKIP,
    EXIT_UNSUPPORTED,
)
from .errors import (
    ConfigError,
    ExistsError,
    FetchError,
    SkipError,
    exit_code_for_exception,
)
from .logconfig import ensure_business_logging, get_logger
from .paths import resolve_paths
from .request import build_request, normalize_params

LOG = get_logger(__name__)

# Resident-worker pacing state: monotonic end time of the last collect() per
# source, so consecutive units keep the exact configured gap regardless of how
# long the previous request took. A one-shot process has no prior entry, so it
# honours the gap once before its (single) collect().
_UNIT_LAST_END: Dict[str, float] = {}


def _pace_unit(source: str, gap_s: float) -> None:
    """Space two consecutive fetch units of ``source`` by at least ``gap_s``."""
    if gap_s <= 0:
        return
    last = _UNIT_LAST_END.get(source)
    if last is None:
        time.sleep(gap_s)
        return
    wait = gap_s - (time.monotonic() - last)
    if wait > 0:
        time.sleep(wait)


def _adapter_class_name(source: str) -> str:
    """Resolve ``source`` to its adapter class by naming convention."""
    parts = [part for part in str(source).lower().split("_") if part]
    return "".join(part[:1].upper() + part[1:] for part in parts) + "Adapter"


def _register_adapters(manager: "AdapterManager") -> None:
    """Register adapters for every configured source.

    Imports stay inside this function: the module also backs the
    ``--resolve-paths`` fast path, which must not pay for pandas,
    darwin-collector or vendor SDKs (~2.4s per unit process). The source list
    comes from ``fetcher.json``, so adding a source needs no edit here.
    """
    import importlib

    for raw in config.sources():
        source = str(raw).lower()
        module = importlib.import_module(f".adapters.{source}", __package__)
        adapter_class = getattr(module, _adapter_class_name(source))
        manager.register(source, adapter_class)


def _auth_env_names(auth: Dict[str, Any]) -> list[str]:
    """Normalise auth ``env`` to an ordered list of env names.

    A single string stays a one-element list; a list gives an ordered fallback
    chain (first non-empty wins), e.g. ftshare's key pool versus legacy key.
    """
    env = auth.get("env")
    if isinstance(env, str):
        return [env] if env else []
    if isinstance(env, (list, tuple)):
        return [name for name in env if isinstance(name, str) and name]
    return []


def _resolve_credentials(source: str) -> Optional[Dict[str, Any]]:
    """Read a source's API key from the environment at runtime.

    The key is never logged or printed. Comma-separated values are passed
    through verbatim; darwin-collector's KeyPool splits and rotates them.
    The credentials dict key comes from the auth config's ``cred_key``
    (default ``api_key``); tushare/tickflow declare ``token``.
    """
    auth = config.auth_config(source)
    if not auth or str(auth.get("type", "none")) == "none":
        return None
    for name in _auth_env_names(auth):
        value = os.environ.get(name)
        if value:
            return {str(auth.get("cred_key", "api_key")): value}
    return None


def _fetch_error_label(exc: FetchError) -> str:
    """Human-facing prefix for a fetch-stage diagnostic.

    Mirrors the clean tier's ``SKIP clean:`` / ``CONFIG clean:`` / ``FAIL clean:``
    labels so both tiers read the same way in a mixed console log.
    """
    if isinstance(exc, SkipError):
        return "SKIP"
    if isinstance(exc, ConfigError):
        return "CONFIG"
    return "FAIL"


def _batch_unit_paths(
    args: Dict[str, Any], *, source: str, fetch_type: str, root: Path
) -> Dict[str, Any]:
    """Resolve a unit's data/manifest paths for the batch protocol.

    Pure string work (no I/O), and deliberately tolerant: a config error here
    must not hide the exit code that ``run_fetch`` just returned.
    """
    try:
        type_config = config.type_config(source, fetch_type)
        params = normalize_params(
            args, type_config=type_config, source=source, fetch_type=fetch_type
        )
        data_path, manifest_path = resolve_paths(
            params=params,
            type_config=type_config,
            root=root,
            outfile=args.get("outfile"),
            manifest=args.get("manifest"),
        )
    except (FetchError, ConfigError, KeyError, ValueError) as exc:
        return {"error": f"path resolution failed: {exc}"}
    return {
        "data_path": _rel(root, data_path),
        "manifest_path": _rel(root, manifest_path),
        "date_key": data_path.parent.name,
        "filename": data_path.stem,
        "datex": str(params.get("datex") or ""),
        "date": str(params.get("date") or ""),
    }


def _rel(root: Path, path: Path) -> str:
    """Return ``path`` relative to ``root`` in POSIX form (absolute if outside).

    The shell wrapper resolves every path against its own ``--root``, so the
    helper's output must be root-relative and slash-separated.
    """
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _log_fetch_error(exc: FetchError) -> None:
    """Emit a fetch-stage error at a level that matches its meaning.

    A SKIP (mindate gate, permanent skip) is an expected outcome, so it is a
    WARNING; a real fault stays an ERROR. Both keep their ``SKIP fetch:`` /
    ``FAIL fetch:`` console prefix so a human log reads the same as before.
    """
    message = "%s fetch: %s"
    level = LOG.warning if isinstance(exc, SkipError) else LOG.error
    level(message, _fetch_error_label(exc), exc)


def run_fetch(
    args: Dict[str, Any], *, manager: "AdapterManager | None" = None
) -> int:
    """Fetch one unit. ``manager`` lets a caller reuse one adapter set.

    A fresh ``AdapterManager`` caches its adapter instances (and therefore the
    SDK login) for the life of the process; the resident worker passes its own
    so every unit it serves shares one login. Single-unit callers pass nothing
    and keep the original one-manager-per-process behaviour -- including the
    teardown: a manager this call created is closed, a borrowed one is not.
    """
    started = datetime.now(timezone.utc)
    # Diagnostics below go through the leveled logger; make sure a console
    # handler exists even when this tier is called directly (no entry point).
    ensure_business_logging("fetch")

    if args.get("list-types"):
        # Printed here rather than via a darwin-cli Action: a bool Action with
        # default False prevents --help from short-circuiting in darwin-cli 0.3.2.
        listing_source = str(args.get("source") or "").lower()
        if listing_source:
            print(f"# source: {listing_source}")
            for name in config.list_types(listing_source):
                cfg = config.type_config(listing_source, name)
                print(f"{name}\t{cfg.get('help', '') if cfg else ''}")
        return EXIT_OK

    source = str(args.get("source") or "").lower()

    fetch_type = str(args.get("type") or "")

    if not fetch_type:
        LOG.error("--type is required")
        return EXIT_CONFIG

    if source not in config.sources():
        LOG.error("Unsupported source: %s", source)
        return EXIT_UNSUPPORTED

    type_config = config.type_config(source, fetch_type)
    if not type_config:
        LOG.error("Unsupported type: %s/%s", source, fetch_type)
        return EXIT_UNSUPPORTED

    root = Path(args.get("root") or Path.cwd()).resolve()

    if args.get("resolve-paths"):
        # Shell-tier helper: print resolved paths as one TSV line and exit
        # before any auth/network work, so fetch_wrapper.sh can locate the
        # manifest and checkpoint coordinates without duplicating the path
        # templates in bash.
        if args.get("items-stdin") or args.get("units-stdin"):
            # Batch helpers for the shell pre-filter: path templates are
            # python-owned (HANDOFF §18), so the shell resolves the whole unit
            # plane (dates × items) in ONE process before checking done./skip.
            # --units-stdin: stdin `date<TAB>item` -> 8 '|'-separated columns
            #   date | item | data_rel | manifest_rel | date_key | filename
            #   | datex | date   (pipe, not TAB: bash read collapses runs of
            #   IFS-whitespace TAB and would shift fields when item is empty)
            # --items-stdin: stdin `item` -> legacy 7 TAB-separated columns
            units_mode = bool(args.get("units-stdin"))
            for raw in sys.stdin:
                line = raw.rstrip("\r\n")
                if not line.strip():
                    continue
                if units_mode:
                    parts = line.split("\t", 1)
                    date_val = parts[0].strip()
                    item_val = parts[1].strip() if len(parts) > 1 else ""
                else:
                    date_val = ""
                    item_val = line.strip()
                item_args = dict(args)
                item_args.pop("items-stdin", None)
                item_args.pop("units-stdin", None)
                if date_val:
                    item_args["date"] = date_val
                    item_args.pop("start-date", None)
                    item_args.pop("end-date", None)
                if item_val:
                    item_args["symbol"] = item_val
                else:
                    item_args.pop("symbol", None)
                item_params = normalize_params(
                    item_args,
                    type_config=type_config,
                    source=source,
                    fetch_type=fetch_type,
                )
                item_data, item_manifest = resolve_paths(
                    params=item_params,
                    type_config=type_config,
                    root=root,
                    outfile=args.get("outfile"),
                    manifest=args.get("manifest"),
                )
                columns = (
                    [
                        date_val,
                        item_val,
                        _rel(root, item_data),
                        _rel(root, item_manifest),
                        item_data.parent.name,
                        item_data.stem,
                        str(item_params.get("datex") or ""),
                        str(item_params.get("date") or ""),
                    ]
                    if units_mode
                    else [
                        line.strip(),
                        _rel(root, item_data),
                        _rel(root, item_manifest),
                        item_data.parent.name,
                        item_data.stem,
                        str(item_params.get("datex") or ""),
                        str(item_params.get("date") or ""),
                    ]
                )
                print("|".join(columns) if units_mode else "\t".join(columns))
            return EXIT_OK

        params_for_paths = normalize_params(
            args, type_config=type_config, source=source, fetch_type=fetch_type
        )
        data_path, manifest_path = resolve_paths(
            params=params_for_paths,
            type_config=type_config,
            root=root,
            outfile=args.get("outfile"),
            manifest=args.get("manifest"),
        )

        # The trailing datex / date fields let the shell wrapper pin both the
        # run day and the resolved trading day for the fetching process, so a
        # run that straddles local midnight still resolves to a single
        # {datex_c} directory and a single trading day.
        print(
            "\t".join(
                [
                    _rel(root, data_path),
                    _rel(root, manifest_path),
                    data_path.parent.name,
                    data_path.stem,
                    str(params_for_paths.get("datex") or ""),
                    str(params_for_paths.get("date") or ""),
                ]
            )
        )
        return EXIT_OK

    # Heavy deps (pandas via writer, darwin-collector via the adapters) load
    # only past the resolve-paths fast path above.
    from darwin_collector import AdapterManager

    from .writer import Writer

    writer = Writer(root)
    # Fetch-level arguments only. Paths and CLI plumbing stay out of the
    # manifest: they are wrapper/batch context and belong in the done record.
    fetch_params: Dict[str, Any] = {
        key: value
        for key, value in args.items()
        if value is not None
        and key not in {
            "root", "outfile", "manifest", "resolve-paths", "list-types",
            "help", "sleep",
        }
    }
    owns_manager = manager is None
    if manager is None:
        manager = AdapterManager()
        _register_adapters(manager)

    dry_run = bool(args.get("dry-run"))
    data_path: Optional[Path] = None
    manifest_path: Optional[Path] = None

    try:
        # Build request from normalized + rendered params.
        params_for_paths = normalize_params(
            args, type_config=type_config, source=source, fetch_type=fetch_type
        )

        # Per-key fallback chain: type -> source -> common -> default
        # (old-fetch's resolve_rate_limit, with the knobs the collector takes).
        rate_limit_cfg = config.rate_limit(source, type_config)

        credentials = _resolve_credentials(source)
        auth_cfg = config.auth_config(source)
        if auth_cfg.get("required") and not credentials:
            env_names = _auth_env_names(auth_cfg)
            raise ConfigError(
                f"Source {source} requires an API key from env "
                f"{' or '.join(env_names) if env_names else '<unknown>'}"
            )

        request = build_request(
            source=source,
            type_config=type_config,
            cli_args=args,
            fetch_type=fetch_type,
            rate_limit=rate_limit_cfg,
            credentials=credentials,
        )

        data_path, manifest_path = resolve_paths(
            params=params_for_paths,
            type_config=type_config,
            root=root,
            outfile=args.get("outfile"),
            manifest=args.get("manifest"),
        )

        # Existence gate runs BEFORE the mindate gate: an already-materialised
        # parquet is a settled unit, not a fetch decision. Reporting exit 6 here
        # lets the wrapper backfill done. + emit the clean event even for old
        # dates (e.g. migrated data), whereas the mindate gate would turn it
        # into skip. and strand the data outside clean. A real fetch (no file)
        # still honours mindate below. --overwrite explicitly opts out.
        if data_path.is_file() and not args.get("overwrite"):
            raise ExistsError(f"data file already exists: {data_path}")

        # mindate gate follows the reference implementation: compare the
        # compacted end_date only. Single-date types get end_date from the
        # date-expansion step above, so etf_daily (mindate) is gated as well.
        mindate = type_config.get("mindate")
        if mindate:
            end_date = params_for_paths.get("end_date")
            if isinstance(end_date, str) and end_date.replace("-", "") < str(mindate).replace("-", ""):
                raise SkipError(f"end_date {end_date} < mindate {mindate}")

        # Unit-level pacing (config rate_limit.interval, or CLI --sleep
        # override). Placed past the exists/mindate gates so units that never
        # call the source do not pay it. page_interval, if set, is handled
        # separately inside the collector's pagination policy.
        sleep_override = args.get("sleep")
        try:
            gap = (
                float(rate_limit_cfg.get("interval") or 0)
                if sleep_override in (None, "")
                else float(sleep_override)
            )
        except (TypeError, ValueError):
            LOG.error("invalid --sleep: %s", sleep_override)
            return EXIT_CONFIG
        _pace_unit(source, gap)
        try:
            result = manager.collect(request)
        finally:
            _UNIT_LAST_END[source] = time.monotonic()
        frame = result.to_dataframe()

        # Make retry visible: a `fail.` record used to be indistinguishable
        # between "one clean network error" and "exhausted N attempts with
        # backoff", which is exactly what an operator needs to know before
        # deciding whether to raise the rate-limit budget or fix the request.
        # One clean attempt is the common case, so keep it at DEBUG and only
        # surface real retries at INFO.
        attempts = int(getattr(result, "attempts", 1) or 1)
        fetch_params["attempts"] = attempts
        (LOG.info if attempts > 1 else LOG.debug)(
            "ATTEMPTS %s/%s: %d (max_retries=%s)",
            source, fetch_type, attempts,
            (type_config.get("rate_limit") or {}).get("max_retries", "default"),
        )

        write = writer.write(
            frame,
            data_path=data_path,
            manifest_path=manifest_path,
            started_at=started,
            params=fetch_params,
            overwrite=bool(args.get("overwrite")),
            dry_run=dry_run,
            csv=bool(args.get("csv")),
            source=source,
            fetch_type=fetch_type,
        )
        # Per-write details (row count, emptiness, target parquet path) are
        # DEBUG: the unit's terminal state is already reported at INFO by
        # fetch-wrapper, and a 0-row result still raises SUSPICIOUS-EMPTY with
        # its full params (WARNING for current-day data, INFO for event types).
        LOG.debug(
            "fetch %s/%s: rows=%d empty=%s -> %s",
            source,
            fetch_type,
            write.rows,
            write.empty,
            data_path,
        )
        # An empty frame is a legitimate outcome (holiday, no listing yet), but
        # it is also how a *wrong* request looks: a bad symbol, a mistyped
        # parameter, a date outside the listing. Those must not pass silently
        # as "no data today". Event/history-range types in
        # fetcher.suspicious_empty_exempt are expected to be empty: log INFO
        # and skip the batch marker so they do not dilute readiness alerts.
        if write.empty and not dry_run:
            exempt = f"{source}/{fetch_type}" in config.suspicious_empty_exempt()
            log_fn = LOG.info if exempt else LOG.warning
            log_fn(
                "SUSPICIOUS-EMPTY %s/%s: 0 rows for params=%s -- confirm the "
                "date/symbol are inside the source's coverage%s",
                source,
                fetch_type,
                {k: v for k, v in fetch_params.items() if k not in ("root",)},
                " (event/history-range type: expected empty)"
                if exempt
                else "",
            )
            # A resident worker's stderr goes to its own log, not the wrapper's
            # stdout, so the batch's grep of the wrapper output misses this
            # warning. A marker file gives the batch an exact per-unit signal.
            if not exempt:
                marker = os.environ.get("DFX_SUSPICIOUS_EMPTY_MARKER")
                if marker:
                    try:
                        with open(marker, "a", encoding="utf-8") as fh:
                            fh.write("1\n")
                    except OSError:
                        pass
        return EXIT_OK

    except KeyboardInterrupt:
        LOG.warning("INTERRUPT fetch: KeyboardInterrupt")
        if manifest_path is not None and not dry_run:
            writer.write_manifest_only(
                manifest_path=manifest_path,
                status="interrupted",
                exit_code=EXIT_INTERRUPTED,
                started_at=started,
                params=fetch_params,
                error="KeyboardInterrupt",
                source=source,
                fetch_type=fetch_type,
            )
        return EXIT_INTERRUPTED
    except FetchError as exc:
        if manifest_path is not None and not dry_run:
            # Exit 6 (parquet predates this run): an existing manifest already
            # describes that parquet and is the wrapper's backfill evidence —
            # clobbering it with a "failed" record would break the D19
            # idempotent backfill. Only record when no manifest exists yet.
            clobber = isinstance(exc, ExistsError) and manifest_path.is_file()
            if not clobber:
                writer.write_manifest_only(
                    manifest_path=manifest_path,
                    status="skipped" if exc.exit_code == EXIT_SKIP else "failed",
                    exit_code=exc.exit_code,
                    started_at=started,
                    params=fetch_params,
                    error=str(exc),
                    source=source,
                    fetch_type=fetch_type,
                )
        # Mirror the clean tier (cleaner.run_clean): surface the reason on
        # stderr so a human at the console / a CI log sees it, not only the
        # sidecar manifest. Exit 6 is the designed idempotency signal (the
        # wrapper turns it into D19 backfill), so it stays manifest-only to
        # avoid flooding stderr on every idempotent re-run in a large batch.
        if not isinstance(exc, ExistsError):
            _log_fetch_error(exc)
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - mapped to the fetch-stage exit-code protocol
        code = exit_code_for_exception(exc)
        if manifest_path is not None and not dry_run:
            writer.write_manifest_only(
                manifest_path=manifest_path,
                status="failed",
                exit_code=code,
                started_at=started,
                params=fetch_params,
                error=f"{type(exc).__name__}: {exc}",
                source=source,
                fetch_type=fetch_type,
            )
        LOG.error("FAIL fetch: %s: %s", type(exc).__name__, exc)
        return code
    finally:
        # Only tear the adapters down when this call owns them. A caller that
        # passes ``manager`` (the resident worker) keeps the adapter -- and its
        # login -- alive across units; closing it here would make every unit
        # pay a login *and* a logout (measured: 1.5 s + 1.7 s for baostock).
        if owns_manager:
            manager.close()


__all__ = ["run_fetch", "resolve_paths", "_register_adapters"]
