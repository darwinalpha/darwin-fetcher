#src/darwin_fetcher/fetcher.py
"""Fetch orchestration: config -> request -> collect -> write -> exit code.

Stateless by design: checkpoint (done-tier) decisions belong to the shell
wrapper, which derives them from the exit code plus the manifest. This module
never reads or writes ``data/done``.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from darwin_collector import AdapterManager, CollectResult
from darwin_collector.adapters.baostock import BaostockAdapter
from darwin_collector.adapters.finzdata import FinzdataAdapter
from darwin_collector.adapters.ftshare import FtshareAdapter
from darwin_collector.adapters.massive import MassiveAdapter
from darwin_collector.adapters.ohlcvault import OhlcvaultAdapter
from darwin_collector.adapters.tickflow import TickflowAdapter
from darwin_collector.adapters.tushare import TushareAdapter
from darwin_collector.adapters.yfinance import YfinanceAdapter
from darwin_collector.adapters.zzshare import ZzshareAdapter

from . import config
from .constants import (
    EXIT_CONFIG,
    EXIT_OK,
    EXIT_SKIP,
    EXIT_UNSUPPORTED,
)
from .errors import (
    ConfigError,
    ExistsError,
    FetchError,
    SkipError,
    UnsupportedError,
    exit_code_for_exception,
)
from .logconfig import ensure_business_logging, get_logger
from .paths import resolve_paths
from .request import (
    build_request,
    canonicalize_param_keys,
    compact_dates_in_params,
    ensure_datex_in_params,
    ensure_default_date_in_params,
    ensure_year_month_in_params,
    expand_date_range_in_params,
    normalize_dates_in_params,
)
from .writer import Writer

LOG = get_logger(__name__)


def _register_adapters(manager: AdapterManager) -> None:
    """Register the built-in adapters provided by darwin-collector."""
    manager.register("baostock", BaostockAdapter)
    manager.register("massive", MassiveAdapter)
    manager.register("finzdata", FinzdataAdapter)
    manager.register("yfinance", YfinanceAdapter)
    manager.register("tushare", TushareAdapter)
    manager.register("ohlcvault", OhlcvaultAdapter)
    manager.register("tickflow", TickflowAdapter)
    manager.register("ftshare", FtshareAdapter)
    manager.register("zzshare", ZzshareAdapter)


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


def _params_for_paths(
    args: Dict[str, Any],
    source: str,
    fetch_type: str,
    type_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Normalize CLI args into the template context used for path rendering.

    Shared by ``run_fetch`` and the ``--resolve-paths`` helper so the shell
    wrapper always sees exactly the paths the writer will produce.
    """
    params: Dict[str, Any] = {
        key: value
        for key, value in canonicalize_param_keys(args).items()
        if value is not None and key != "root"
    }
    # Path templates legitimately reference {source} and {type}.
    params["source"] = source
    params["type"] = fetch_type
    cfg = type_config if type_config is not None else config.type_config(source, fetch_type)
    exchange = cfg.get("exchange")
    params = ensure_default_date_in_params(
        params,
        cli_args=cfg.get("cli_args") or [],
        exchange=exchange,
    )
    params = normalize_dates_in_params(params)
    params = expand_date_range_in_params(params)
    params = ensure_year_month_in_params(params)
    params = compact_dates_in_params(params)
    params = ensure_datex_in_params(params, exchange=exchange)
    return params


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


def _log_fetch_error(exc: FetchError) -> None:
    """Emit a fetch-stage error at a level that matches its meaning.

    A SKIP (mindate gate, permanent skip) is an expected outcome, so it is a
    WARNING; a real fault stays an ERROR. Both keep their ``SKIP fetch:`` /
    ``FAIL fetch:`` console prefix so a human log reads the same as before.
    """
    message = "%s fetch: %s"
    level = LOG.warning if isinstance(exc, SkipError) else LOG.error
    level(message, _fetch_error_label(exc), exc)


def run_fetch(args: Dict[str, Any]) -> int:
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
        params_for_paths = _params_for_paths(args, source, fetch_type, type_config)
        data_path, manifest_path = resolve_paths(
            params=params_for_paths,
            type_config=type_config,
            root=root,
            outfile=args.get("outfile"),
            manifest=args.get("manifest"),
        )

        def _rel(p: Path) -> str:
            try:
                return p.relative_to(root).as_posix()
            except ValueError:
                return p.as_posix()

        # The trailing datex / date fields let the shell wrapper pin both the
        # run day and the resolved trading day for the fetching process, so a
        # run that straddles local midnight still resolves to a single
        # {datex_c} directory and a single trading day.
        print(
            "\t".join(
                [
                    _rel(data_path),
                    _rel(manifest_path),
                    data_path.parent.name,
                    data_path.stem,
                    str(params_for_paths.get("datex") or ""),
                    str(params_for_paths.get("date") or ""),
                ]
            )
        )
        return EXIT_OK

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
    manager = AdapterManager()
    _register_adapters(manager)

    dry_run = bool(args.get("dry-run"))
    data_path: Optional[Path] = None
    manifest_path: Optional[Path] = None

    try:
        # Build request from normalized + rendered params.
        params_for_paths = _params_for_paths(args, source, fetch_type, type_config)

        rate_limit_cfg = {}
        source_cfg = config.setting(f"adapter.{source}.fetch", {}) or {}
        if isinstance(source_cfg, dict):
            rate_limit_cfg = source_cfg.get("rate_limit") or {}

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

        result: CollectResult = manager.collect(request)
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
                exit_code=130,
                started_at=started,
                params=fetch_params,
                error="KeyboardInterrupt",
            )
        return 130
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
