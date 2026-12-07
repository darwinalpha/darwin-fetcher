#src/darwin_fetcher/fetcher.py
"""Fetch orchestration: config -> request -> collect -> write -> exit code.

Stateless by design: checkpoint (done-tier) decisions belong to the shell
wrapper, which derives them from the exit code plus the manifest. This module
never reads or writes ``data/done``.
"""

from __future__ import annotations

import os
import sys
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


def _register_adapters(manager: "AdapterManager") -> None:
    """Register this project's adapters with the darwin-collector engine.

    Imported here, not at module scope: this module backs both the fetch run
    and the ``--resolve-paths`` fast path, and a path resolution must not pay
    for pandas, darwin-collector or ten vendor SDKs (~2.4s per unit process).
    """
    from darwin_collector import AdapterManager

    from .adapters import (
        BaostockAdapter,
        FinzdataAdapter,
        FtshareAdapter,
        FuyaoAdapter,
        MassiveAdapter,
        OhlcvaultAdapter,
        TickflowAdapter,
        TushareAdapter,
        YfinanceAdapter,
        ZzshareAdapter,
    )

    manager.register("baostock", BaostockAdapter)
    manager.register("massive", MassiveAdapter)
    manager.register("finzdata", FinzdataAdapter)
    manager.register("yfinance", YfinanceAdapter)
    manager.register("tushare", TushareAdapter)
    manager.register("ohlcvault", OhlcvaultAdapter)
    manager.register("tickflow", TickflowAdapter)
    manager.register("ftshare", FtshareAdapter)
    manager.register("zzshare", ZzshareAdapter)
    manager.register("fuyao", FuyaoAdapter)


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
    env_name = auth.get("env")
    if not isinstance(env_name, str) or not env_name:
        return None
    value = os.environ.get(env_name)
    if not value:
        return None
    return {str(auth.get("cred_key", "api_key")): value}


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


def _run_fetch_batch(
    args: Dict[str, Any], *, source: str, manager: "AdapterManager | None" = None
) -> int:
    """Serve many units in ONE process (``--fetch-batch``, opt-in).

    Protocol is TSV, mirroring ``--resolve-paths --items-stdin`` (a shell
    helper, no JSON dependency on the caller side):

        stdin   id | type | date | symbol | start | end
        stdout  id | exit_code | data_rel | manifest_rel | date_key |
                filename | elapsed_ms | started_at | finished_at | error

    ``date`` is empty for range units (hist): the range IS their date
    dimension, so it rides in ``start``/``end``.

    Why ``|`` and not TAB: bash's ``read`` treats TAB as IFS whitespace and
    collapses runs of it, so an empty field would shift every later field.

    ``symbol`` may be empty (cross-section units). stdout carries the protocol
    ONLY: anything a unit prints is diverted to stderr, and logging already
    goes through the logger, so a caller can pipe the stream safely.

    Why this exists: a fresh process per unit re-imports pandas (~2s) and
    re-runs the adapter's login (baostock ~6.5s measured). One process per
    (source, date) pays that once and reuses the manager's cached adapter,
    which is exactly the process-lifetime cache darwin-collector already has.

    A unit that fails stays a unit: FetchError maps to its own exit code, an
    unexpected exception to EXIT_ERROR, and the loop continues. The shell still
    derives done./empty./skip./fail. from (exit code, manifest), so checkpoint
    ownership does not move.
    """
    import contextlib
    import io
    import time

    config.load_config()
    root = Path(args.get("root") or Path.cwd()).resolve()
    # Windows text stdout would translate \n to \r\n and hand the shell a
    # trailing CR on every protocol line.
    sys.stdout.reconfigure(newline="\n")

    if source not in config.sources():
        LOG.error("Unsupported source: %s", source)
        return EXIT_UNSUPPORTED

    if manager is None:
        from darwin_collector import AdapterManager

        manager = AdapterManager()
        _register_adapters(manager)

    flags = {
        key: args.get(key)
        for key in ("overwrite", "dry-run", "csv", "outfile", "manifest")
        if args.get(key) is not None
    }

    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        fields = line.split("|")
        while len(fields) < 6:
            fields.append("")
        unit_id, fetch_type, unit_date, unit_symbol, unit_start, unit_end = fields[:6]

        unit_args: Dict[str, Any] = {
            "source": source,
            "type": fetch_type,
            "root": str(root),
            **flags,
        }
        if unit_date:
            unit_args["date"] = unit_date
        if unit_start:
            unit_args["start-date"] = unit_start
        if unit_end:
            unit_args["end-date"] = unit_end
        if unit_symbol:
            unit_args["symbol"] = unit_symbol

        started = time.monotonic()
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        exit_code = EXIT_ERROR
        error = ""
        paths: Dict[str, Any] = {}
        sink = io.StringIO()
        try:
            with contextlib.redirect_stdout(sink):
                exit_code = run_fetch(unit_args, manager=manager)
            paths = _batch_unit_paths(
                unit_args, source=source, fetch_type=fetch_type, root=root
            )
            error = str(paths.pop("error", "") or "")
        except FetchError as exc:
            exit_code = exit_code_for_exception(exc)
            error = str(exc)
        except Exception as exc:  # noqa: BLE001 - one unit must not kill the batch
            LOG.error("batch unit %s failed: %s", unit_id or fetch_type, exc)
            exit_code = EXIT_ERROR
            error = str(exc)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        diverted = sink.getvalue()
        if diverted:
            sys.stderr.write(diverted)
        print(
            "|".join(
                [
                    unit_id,
                    str(exit_code),
                    str(paths.get("data_path") or ""),
                    str(paths.get("manifest_path") or ""),
                    str(paths.get("date_key") or ""),
                    str(paths.get("filename") or ""),
                    str(elapsed_ms),
                    started_at,
                    finished_at,
                    error.replace("|", "/").replace("\n", " "),
                ]
            ),
            flush=True,
        )

    return EXIT_OK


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
    SDK login) for the life of the process; ``--fetch-batch`` passes its own so
    a whole date's symbols share a single login. Single-unit callers pass
    nothing and keep the original one-manager-per-process behaviour.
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

    if args.get("fetch-batch"):
        # Opt-in multi-unit mode: one process serves every unit of a
        # (source, date) -- or a whole source -- so the adapter instance (and
        # its login) is created once instead of once per unit. The default
        # single-unit path below is untouched.
        return _run_fetch_batch(args, source=source, manager=manager)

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
        if args.get("items-stdin"):
            # Batch helper (B5): the shell pre-filters loop items whose fetch
            # checkpoint already exists, which needs the python-owned
            # date_key/filename. Resolve the whole item list in ONE process --
            # a process per item would cost more than the wrapper it saves.
            # Output: item <TAB> data_rel <TAB> manifest_rel <TAB> date_key
            #         <TAB> filename <TAB> datex <TAB> date
            for raw in sys.stdin:
                item = raw.strip()
                if not item:
                    continue
                item_args = dict(args)
                item_args["symbol"] = item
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
                print(
                    "\t".join(
                        [
                            item,
                            _rel(root, item_data),
                            _rel(root, item_manifest),
                            item_data.parent.name,
                            item_data.stem,
                            str(item_params.get("datex") or ""),
                            str(item_params.get("date") or ""),
                        ]
                    )
                )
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
            "|".join(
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
            "root", "outfile", "manifest", "resolve-paths", "list-types", "help",
        }
    }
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
            raise ConfigError(
                f"Source {source} requires an API key from env "
                f"{auth_cfg.get('env', '<unknown>')}"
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

        # mindate gate follows the reference implementation: compare the
        # compacted end_date only. Single-date types get end_date from the
        # date-expansion step above, so etf_daily (mindate) is gated as well.
        mindate = type_config.get("mindate")
        if mindate:
            end_date = params_for_paths.get("end_date")
            if isinstance(end_date, str) and end_date.replace("-", "") < str(mindate).replace("-", ""):
                raise SkipError(f"end_date {end_date} < mindate {mindate}")

        # Existence gate.
        if data_path.is_file() and not args.get("overwrite"):
            raise ExistsError(f"data file already exists: {data_path}")

        result = manager.collect(request)
        frame = result.to_dataframe()

        write = writer.write(
            frame,
            data_path=data_path,
            manifest_path=manifest_path,
            started_at=started,
            params=fetch_params,
            overwrite=bool(args.get("overwrite")),
            dry_run=dry_run,
            csv=bool(args.get("csv")),
        )
        LOG.info(
            "fetch %s/%s: rows=%d empty=%s -> %s",
            source,
            fetch_type,
            write.rows,
            write.empty,
            data_path,
        )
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
            )
        LOG.error("FAIL fetch: %s: %s", type(exc).__name__, exc)
        return code
    finally:
        manager.close()


__all__ = ["run_fetch", "resolve_paths", "_register_adapters"]
