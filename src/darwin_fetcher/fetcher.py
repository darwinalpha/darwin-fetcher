"""Fetch orchestration: config -> request -> collect -> write -> exit code."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from darwin_collector import AdapterManager, CollectResult
from darwin_collector.adapters.baostock import BaostockAdapter
from darwin_collector.adapters.finzdata import FinzdataAdapter
from darwin_collector.adapters.massive import MassiveAdapter
from darwin_collector.adapters.yfinance import YfinanceAdapter

from . import config_loader
from . import done as done_tier
from .constants import (
    DEFAULT_DONE_DIR,
    EXIT_CONFIG,
    EXIT_EXISTS,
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
from .request import (
    build_request,
    canonicalize_param_keys,
    compact_dates_in_params,
    ensure_year_month_in_params,
    expand_date_range_in_params,
    normalize_dates_in_params,
    render_template,
)
from .writer import Writer, WriteResult


def _register_adapters(manager: AdapterManager) -> None:
    """Register the built-in adapters provided by darwin-collector."""
    manager.register("baostock", BaostockAdapter)
    manager.register("massive", MassiveAdapter)
    manager.register("finzdata", FinzdataAdapter)
    manager.register("yfinance", YfinanceAdapter)


def _resolve_credentials(source: str) -> Optional[Dict[str, Any]]:
    """Read a source's API key from the environment at runtime.

    The key is never logged or printed. Comma-separated values are passed
    through verbatim; darwin-collector's KeyPool splits and rotates them.
    """
    auth = config_loader.auth_config(source)
    if not auth or str(auth.get("type", "none")) == "none":
        return None
    env_name = auth.get("env")
    if not isinstance(env_name, str) or not env_name:
        return None
    value = os.environ.get(env_name)
    if not value:
        return None
    return {"api_key": value}


def resolve_paths(
    *,
    params: Dict[str, Any],
    type_config: Dict[str, Any],
    root: Path,
    outfile: Optional[str],
    manifest: Optional[str],
) -> tuple[Path, Path]:
    """Resolve parquet and manifest paths from config templates."""
    if outfile:
        data_path = Path(outfile)
        if not data_path.is_absolute():
            data_path = root / data_path
    else:
        raw_dir = config_loader.setting("fetcher.storage.raw_dir", "data/raw")
        path_dir = render_template(type_config.get("path_dir", "{type}/{year}"), params)
        filename = render_template(type_config.get("filename", "{date_c}"), params)
        data_path = root / str(raw_dir) / str(path_dir) / f"{filename}.parquet"

    if manifest:
        manifest_path = Path(manifest)
        if not manifest_path.is_absolute():
            manifest_path = root / manifest_path
    else:
        manifest_path = data_path.with_name(data_path.name + ".meta.json")
    return data_path, manifest_path


def run_fetch(args: Dict[str, Any]) -> int:
    """Run one collection task. Returns a fetch-stage exit code."""
    started = datetime.now(timezone.utc)

    if args.get("list-types"):
        # Printed here rather than via a darwin-cli Action: a bool Action with
        # default False prevents --help from short-circuiting in darwin-cli 0.3.2.
        listing_source = str(args.get("source") or "").lower()
        if listing_source:
            print(f"# source: {listing_source}")
            for name in config_loader.list_types(listing_source):
                cfg = config_loader.type_config(listing_source, name)
                print(f"{name}\t{cfg.get('help', '') if cfg else ''}")
        return EXIT_OK

    source = str(args.get("source") or "").lower()
    fetch_type = str(args.get("type") or "")

    if not fetch_type:
        print("--type is required", file=sys.stderr)
        return EXIT_CONFIG

    if source not in config_loader.sources():
        print(f"Unsupported source: {source}", file=sys.stderr)
        return EXIT_UNSUPPORTED

    type_config = config_loader.type_config(source, fetch_type)
    if not type_config:
        print(f"Unsupported type: {source}/{fetch_type}", file=sys.stderr)
        return EXIT_UNSUPPORTED

    root = Path(args.get("root") or Path.cwd()).resolve()
    writer = Writer(root)
    manager = AdapterManager()
    _register_adapters(manager)

    dry_run = bool(args.get("dry-run"))
    data_path: Optional[Path] = None
    manifest_path: Optional[Path] = None
    done_base: Optional[Path] = None
    # Set when the checkpoint itself short-circuits the run: the on-disk
    # manifest belongs to the earlier completed run and must stay untouched.
    checkpoint_hit = False

    def write_checkpoint(prefix: Optional[str], *, exit_code: int, status: str,
                         error: str = "", rows: int = 0) -> None:
        """Persist one checkpoint record unless dry-run or not applicable."""
        if done_base is None or prefix is None or dry_run or checkpoint_hit:
            return
        done_tier.write_unit_record(
            done_base,
            prefix,
            {
                "stage": "fetch",
                "unit": done_base.name,
                "exit_code": exit_code,
                "status": status,
                "rows": rows,
                "error": error,
            },
            manifest_path=manifest_path,
        )

    try:
        # Build request from normalized + rendered params.
        params_for_paths: Dict[str, Any] = {
            key: value
            for key, value in canonicalize_param_keys(args).items()
            if value is not None and key != "root"
        }
        # Path templates legitimately reference {source} and {type}.
        params_for_paths["source"] = source
        params_for_paths["type"] = fetch_type
        params_for_paths = normalize_dates_in_params(params_for_paths)
        params_for_paths = expand_date_range_in_params(params_for_paths)
        params_for_paths = ensure_year_month_in_params(params_for_paths)
        params_for_paths = compact_dates_in_params(params_for_paths)

        rate_limit_cfg = {}
        source_cfg = config_loader.setting(f"adapter.{source}.fetch", {}) or {}
        if isinstance(source_cfg, dict):
            rate_limit_cfg = source_cfg.get("rate_limit") or {}

        credentials = _resolve_credentials(source)
        auth_cfg = config_loader.auth_config(source)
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

        # Checkpoint tier: mirror the raw tree (date_key is the rendered
        # path_dir's last segment), skip processed units, reset on overwrite.
        # Custom --outfile runs bypass checkpoints entirely. The configured
        # storage.done_dir already includes the stage segment ("data/done/fetch").
        if not args.get("outfile"):
            done_dir_setting = (
                config_loader.setting("fetcher.storage.done_dir")
                or f"{DEFAULT_DONE_DIR}/fetch"
            )
            done_base = done_tier.done_base_path(
                root,
                source=source,
                ftype=fetch_type,
                date_key=data_path.parent.name,
                filename=data_path.stem,
                done_dir=str(done_dir_setting),
            )
            if args.get("overwrite"):
                done_tier.clear_unit(done_base)
            elif done_tier.is_processed(done_base):
                checkpoint_hit = True
                raise ExistsError(f"checkpoint record already exists: {done_base.name}")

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

        written: WriteResult = writer.write(
            frame,
            data_path=data_path,
            manifest_path=manifest_path,
            started_at=started,
            overwrite=bool(args.get("overwrite")),
            dry_run=dry_run,
            csv=bool(args.get("csv")),
        )
        write_checkpoint(
            done_tier.prefix_for_exit_code(EXIT_OK, rows=written.rows),
            exit_code=EXIT_OK,
            status="empty" if written.empty else "success",
            rows=written.rows,
        )
        return EXIT_OK

    except KeyboardInterrupt:
        if manifest_path is not None and not dry_run:
            writer.write_manifest_only(
                manifest_path=manifest_path,
                status="interrupted",
                exit_code=130,
                started_at=started,
                error="KeyboardInterrupt",
            )
        return 130
    except FetchError as exc:
        if manifest_path is not None and not checkpoint_hit and not dry_run:
            writer.write_manifest_only(
                manifest_path=manifest_path,
                status="skipped" if exc.exit_code == EXIT_SKIP else "failed",
                exit_code=exc.exit_code,
                started_at=started,
                error=str(exc),
            )
        write_checkpoint(
            done_tier.prefix_for_exit_code(exc.exit_code),
            exit_code=exc.exit_code,
            status="skipped" if exc.exit_code == EXIT_SKIP else "failed",
            error=str(exc),
        )
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - mapped to the fetch-stage exit-code protocol
        code = exit_code_for_exception(exc)
        if manifest_path is not None and not checkpoint_hit and not dry_run:
            writer.write_manifest_only(
                manifest_path=manifest_path,
                status="failed",
                exit_code=code,
                started_at=started,
                error=f"{type(exc).__name__}: {exc}",
            )
        write_checkpoint(
            done_tier.prefix_for_exit_code(code),
            exit_code=code,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        return code
    finally:
        manager.close()


__all__ = ["run_fetch", "resolve_paths", "_register_adapters"]
