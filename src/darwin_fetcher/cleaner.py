#src/darwin_fetcher/cleaner.py
"""Clean stage python tier.

Unit of work = one fetch done record (D23 snapshot): the record points at a
raw parquet via its manifest; cleaning runs that parquet through the
darwin-cleaner engine once per clean type mapped from the fetch type, writes
``data/clean`` outputs with sidecar manifests, and prints a machine-readable
``CLEAN_RESULT`` line as its last stdout output.

Layering mirrors ``run_fetch``: this module never reads or writes
``data/done`` — clean done records are wrapper-owned (D19-style pure function
of the exit code plus the sidecar manifests). Freshness (which fetch done
needs cleaning) is also a wrapper/batch concern.

Contracts come from ``cleaner.clean_type.*`` (clean.d/*.json, migrated from
old-fetch with the shared ``base`` unioned application-side by
``config.clean_type_config``); per-source field rules come from
``adapter.<source>.clean.*``. The engine itself is darwin-cleaner; this
module only builds Contract/Rules views and handles IO + exit codes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from darwin_cleaner import (
    CleanOptions,
    CleanRequest,
    CleaningEngine,
    Contract,
    FieldSpec,
    FillSpec,
    JsonExtractSpec,
    MiddlewareRegistryImpl,
    ReadOptions,
    RowForkSpec,
    Rules,
    SortSpec,
    TransformSpec,
    TypeSpec,
)
from darwin_cleaner.engine import _signature  # stable combined fingerprint helper

from . import config
from .middlewares import (
    EXTRA_READ_COLUMNS,
    SOURCE_MIDDLEWARES,
    middleware_overrides,
)
from .constants import (
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SKIP,
    MANIFEST_SUFFIX,
)
from .errors import ConfigError, FetchError, SkipError, exit_code_for_exception
from .logconfig import ensure_business_logging, get_logger
from .writer import Writer

LOG = get_logger(__name__)

# Machine-readable last-stdout line, mirroring the fetch wrapper's
# WRAPPER_RESULT contract:
#   CLEAN_RESULT <tab> <exit> <tab> <unit> <tab> <fingerprint> <tab> <outputs_json>
# fingerprint covers contract + rules + middleware registry; the wrapper
# stores it in the clean done record for freshness checks.
CLEAN_RESULT_MARKER = "CLEAN_RESULT"

_ENGINE: Optional[CleaningEngine] = None


def _engine() -> CleaningEngine:
    """Lazily built engine: 12 built-in steps + source-specific middleware (order=16)."""
    global _ENGINE
    if _ENGINE is None:
        registry = MiddlewareRegistryImpl()
        registry.builtins()
        for fn in SOURCE_MIDDLEWARES:
            registry.register(fn)
        _ENGINE = CleaningEngine(registry)
    return _ENGINE


class CleanConfigError(ConfigError):
    """Invalid clean configuration (unknown contract, bad mapping)."""


# ---------------------------------------------------------------- contract


def build_contract(clean_type: str) -> Contract:
    """Convert the merged clean-type config into a darwin-cleaner Contract.

    Raises CleanConfigError when the clean type does not exist.
    """
    cfg = config.clean_type_config(clean_type)
    if not cfg:
        available = ", ".join(config.list_clean_types()) or "(none)"
        raise CleanConfigError(
            f"Unknown clean type '{clean_type}'; available: {available}"
        )

    fields: Dict[str, FieldSpec] = {}
    for name, spec in (cfg.get("fields") or {}).items():
        spec = dict(spec)
        fill_cfg = spec.get("fill")
        fields[str(name)] = FieldSpec(
            name=str(name),
            type=str(spec.get("type", "str")),
            type_def=spec,
            help=str(spec.get("help", "")),
            formula=spec.get("formula"),
            consistency=tuple(spec.get("consistency") or []),
            on_violation=str(spec.get("on_violation", "null")),
            required=spec.get("required"),
            fill=FillSpec(
                strategy=str((fill_cfg or {}).get("strategy", "ffill")),
                max_days=int((fill_cfg or {}).get("max_days", 5)),
                value=(fill_cfg or {}).get("value"),
            )
            if fill_cfg
            else None,
        )

    types: Dict[str, TypeSpec] = {}
    for name, spec in (cfg.get("types") or {}).items():
        spec = dict(spec)
        extra = {
            key: value
            for key, value in spec.items()
            if key not in {"converter", "min", "max", "rel_diff", "abs_diff"}
        }
        types[str(name)] = TypeSpec(
            name=str(name),
            converter=spec.get("converter"),
            min=spec.get("min"),
            max=spec.get("max"),
            rel_diff=float(spec.get("rel_diff", 0.003)),
            abs_diff=float(spec.get("abs_diff", 0.01)),
            extra=extra,
        )

    sort_cfg = cfg.get("sort") or {}
    sort = tuple(
        SortSpec(field=str(field_name), direction=str(direction))
        for field_name, direction in sort_cfg.items()
    )

    return Contract(
        name=clean_type,
        fields=fields,
        types=types,
        output=tuple(str(name) for name in cfg.get("output") or []),
        keys=tuple(str(name) for name in cfg.get("keys") or []),
        sort=sort,
        enabled=bool(cfg.get("enabled", True)),
    )


def build_rules(source: str, fetch_type: str) -> Rules:
    """Build the engine Rules from the adapter's clean field declarations.

    Dynamic columns missing from raw frames (trade_date/symbol) are handled by
    source-specific middleware at order=16, not by fake constants here; see
    the ``darwin_fetcher.middlewares`` package.
    """
    rules_cfg = config.clean_field_rules(source, fetch_type)
    mapping = {
        str(raw): str(clean)
        for raw, clean in (rules_cfg.get("mapping") or {}).items()
    }
    transform: Dict[str, TransformSpec] = {}
    for field_name, spec in (rules_cfg.get("transform") or {}).items():
        spec = dict(spec)
        if "factor" in spec:
            transform[str(field_name)] = TransformSpec(
                kind="factor", factor=float(spec["factor"])
            )
        elif "action" in spec:
            transform[str(field_name)] = TransformSpec(
                kind="action", action=str(spec["action"])
            )
        else:
            transform[str(field_name)] = TransformSpec(
                kind="value", value=spec.get("value")
            )
    value_map = {
        str(col): {str(k): str(v) for k, v in (table or {}).items()}
        for col, table in (rules_cfg.get("value_map") or {}).items()
    }
    filters = {
        str(key): RowForkSpec(
            key=str(key),
            outputs=tuple(str(o) for o in (spec.get("outputs") or [])),
            field=str(spec["field"]) if spec.get("field") else None,
            regex=spec.get("regex"),
            exclude_regex=spec.get("exclude_regex"),
        )
        for key, spec in (rules_cfg.get("filter") or {}).items()
    }
    json_extract = {
        str(name): JsonExtractSpec(
            column=str(spec.get("source") or name),
            path=tuple(str(p) for p in (spec.get("path") or [])),
        )
        for name, spec in (rules_cfg.get("json_extract") or {}).items()
    }
    return Rules(
        mapping=mapping,
        transform=transform,
        value_map=value_map,
        filters=filters,
        json_extract=json_extract,
    )


def resolve_context(
    source: str, fetch_type: str, record: Dict[str, Any]
) -> Dict[str, Any]:
    """Resolve ``clean.context`` declarations against one fetch done record.

    Returns ``{target column: value from record}``. A declared field missing
    from the record yields ``None`` (rather than the field name) so the engine
    writes a null column and contract validation can report it explicitly.
    """
    declared = config.clean_field_rules(source, fetch_type).get("context") or {}
    return {str(column): record.get(str(field)) for column, field in declared.items()}


def fingerprint_for(source: str, fetch_type: str, clean_types: List[str]) -> str:
    """Recompute the combined rule fingerprint WITHOUT running the engine.

    Freshness input for the wrapper tier: a clean done record is stale when
    its fingerprint disagrees with the current one (contract edit, mapping
    change, middleware set change) -- even though the source data hash is
    unchanged. Uses darwin-cleaner's own signature helpers so the value is
    bit-identical to what a real engine run would embed in its meta.
    """
    contracts = {ct: build_contract(ct) for ct in clean_types}
    rules = build_rules(source, fetch_type)
    declared = config.clean_field_rules(source, fetch_type).get("context") or {}
    request = CleanRequest(
        input="",
        contracts=contracts,
        rules=rules,
        options=CleanOptions(
            middleware_overrides=middleware_overrides(
                source, declared, for_fingerprint=True
            )
        ),
    )
    engine = _engine()
    return _signature(
        engine._contract_signature(request),
        engine._rules_signature(request),
        engine._registry.signature(request.options.middleware_overrides),
    )


# -------------------------------------------------------------------- task


def parse_fetch_done(root: Path, fetch_done: str) -> Dict[str, Any]:
    """Load and validate one fetch done record.

    Returns the record dict with ``_path`` (resolved) and ``_data_path``
    (the raw parquet the record's manifest describes). Raises CleanConfigError
    for structurally invalid input and SkipError when the fetch unit produced
    no data to clean.
    """
    path = Path(fetch_done)
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not path.is_file():
        raise CleanConfigError(f"fetch done record not found: {path}")
    if not path.name.startswith("done."):
        raise CleanConfigError(
            f"not a fetch done record (expected 'done.' prefix): {path.name}"
        )

    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CleanConfigError(f"fetch done record is not valid JSON: {exc}")

    if record.get("status") != "success" or not record.get("rows"):
        raise SkipError(
            f"fetch unit has no data to clean (status={record.get('status')!r}, "
            f"rows={record.get('rows')!r})"
        )

    manifest_rel = record.get("manifest_path") or record.get("manifest") or ""
    if not manifest_rel:
        raise CleanConfigError(f"fetch done record has no manifest_path: {path}")
    data_path = (root / manifest_rel).with_name(
        Path(manifest_rel).name[: -len(MANIFEST_SUFFIX)]
    )
    if not data_path.is_file():
        raise FetchError(f"raw parquet referenced by the done record is missing: {data_path}")

    record["_path"] = path
    record["_data_path"] = data_path
    return record


# ------------------------------------------------------------- run_clean


def run_clean(args: Dict[str, Any]) -> int:
    """Clean one fetch done unit. Returns a clean-stage exit code."""
    started = datetime.now(timezone.utc)
    # See run_fetch: keep the console handler alive for direct/library calls.
    ensure_business_logging("clean")

    if args.get("list-types"):
        for name in config.list_clean_types():
            cfg = config.clean_type_config(name)
            print(f"{name}\t{cfg.get('help', '') if cfg else ''}")
        return EXIT_OK

    fetch_done = args.get("fetch-done")
    if not fetch_done:
        LOG.error("--fetch-done is required")
        return EXIT_CONFIG

    root = Path(args.get("root") or Path.cwd()).resolve()
    writer = Writer(root)
    check = bool(args.get("check"))
    overwrite = bool(args.get("overwrite"))

    try:
        record = parse_fetch_done(root, str(fetch_done))
    except FetchError as exc:
        # A skip-class record (empty/missing data) is an expected state, not a
        # fault; label it accordingly while keeping the exit-code protocol.
        if exc.exit_code == EXIT_SKIP:
            LOG.warning("%s", exc)
        else:
            LOG.error("%s", exc)
        return exc.exit_code

    data_path: Path = record["_data_path"]
    source = str(record.get("source", ""))
    fetch_type = str(record.get("type", ""))
    unit = str(record.get("unit", ""))

    try:
        mapped = config.clean_map_for(source, fetch_type)
        if not mapped:
            raise SkipError(
                f"no clean mapping for {source}/{fetch_type}; nothing to clean"
            )

        requested = args.get("clean-type")
        if requested:
            if requested not in mapped:
                raise CleanConfigError(
                    f"clean type '{requested}' is not mapped for "
                    f"{source}/{fetch_type} (mapped: {', '.join(mapped)})"
                )
            mapped = [requested]

        context = resolve_context(source, fetch_type, record)
        rules = build_rules(source, fetch_type)
        overrides = middleware_overrides(source, context)
        # yfinance daily writes MultiIndex columns as "('Field','TICKER')"
        # strings; the middleware flattens them, so read the full schema.
        if source == "yfinance":
            import pyarrow.parquet as pq

            read_columns: Optional[tuple] = tuple(pq.read_schema(data_path).names)
        else:
            read_columns = None
        outputs: List[Dict[str, Any]] = []
        rows_total = 0

        for clean_type in mapped:
            contract = build_contract(clean_type)
            if not contract.enabled:
                LOG.warning("SKIP clean type %s: disabled", clean_type)
                continue

            result = _engine().clean(
                CleanRequest(
                    input=data_path,
                    contracts={clean_type: contract},
                    rules=rules,
                    options=CleanOptions(
                        middleware_overrides=overrides,
                        read=ReadOptions(
                            columns=read_columns
                            if read_columns is not None
                            else tuple(
                                dict.fromkeys(
                                    list(contract.output)
                                    + list(contract.keys)
                                    + [s.field for s in contract.sort]
                                    + list(rules.mapping)
                                    + list(rules.transform)
                                    + list(EXTRA_READ_COLUMNS)
                                )
                            )
                        ),
                    ),
                )
            )
            if not result.success:
                errors = "; ".join(result.errors) or "engine reported failure"
                raise FetchError(f"clean engine failed for {clean_type}: {errors}")

            out = result.outputs[0]
            frame = out.data
            if not isinstance(frame, pd.DataFrame):
                raise FetchError(
                    f"clean engine returned no data frame for {clean_type}"
                )
            rows_total += int(len(frame))

            if check:
                print(
                    json.dumps(
                        {
                            "clean_type": clean_type,
                            "rows": int(len(frame)),
                            "columns": list(frame.columns),
                            "meta": out.meta.to_dict() if out.meta else {},
                        },
                        ensure_ascii=False,
                    )
                )
                continue

            clean_params = {
                "source": source,
                "type": clean_type,
                "fetch_type": fetch_type,
                "date_key": data_path.parent.name,
            }
            # old-fetch aligned layout: clean_type first so the select stage
            # (source-agnostic) reads one clean_type across sources from a
            # single directory; date_key mirrors the raw tree.
            out_path = (
                root
                / str(config.clean_output_config().get("base_dir", "data/clean"))
                / clean_type
                / source
                / data_path.parent.name
                / f"{data_path.stem}.parquet"
            )
            if out_path.is_file() and not overwrite:
                raise ConfigError(
                    f"clean output already exists (use --overwrite): {out_path}"
                )
            write = writer.write(
                frame,
                data_path=out_path,
                started_at=started,
                params=clean_params,
                overwrite=True,
                csv=bool(args.get("csv")),
            )
            outputs.append(
                {
                    "clean_type": clean_type,
                    "path": write.data_path.relative_to(root).as_posix()
                    if write.data_path
                    else "",
                    "rows": write.rows,
                    "data_hash": "",  # filled from the sidecar manifest below
                    "empty": write.empty,
                    "fingerprint": out.meta.rule_signature if out.meta else "",
                }
            )

        if check:
            return EXIT_OK

        # Fill data hashes from the sidecar manifests (single fact source).
        for entry in outputs:
            rel = entry.get("path") or ""
            if not rel:
                continue
            sidecar = root / (rel + MANIFEST_SUFFIX)
            if sidecar.is_file():
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
                entry["data_hash"] = payload.get("data_hash", "")
                entry["data_size_bytes"] = payload.get("data_size_bytes", 0)

        print(
            "\t".join(
                [
                    CLEAN_RESULT_MARKER,
                    str(EXIT_OK),
                    unit,
                    fingerprint_for(source, fetch_type, [e["clean_type"] for e in outputs]),
                    json.dumps(outputs, ensure_ascii=False),
                ]
            )
        )
        # Same file as the shell tier: makes "which clean type produced which
        # output, and how many rows" answerable from one batch log.
        LOG.info(
            "clean %s: types=%s rows=%d",
            unit,
            ",".join(str(e["clean_type"]) for e in outputs) or "(none)",
            rows_total,
        )
        return EXIT_OK

    except SkipError as exc:
        LOG.warning("SKIP clean: %s", exc)
        return EXIT_SKIP
    except ConfigError as exc:
        LOG.error("CONFIG clean: %s", exc)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        LOG.warning("INTERRUPT clean: KeyboardInterrupt")
        return 130
    except Exception as exc:  # noqa: BLE001 - mapped to the clean-stage exit-code protocol
        code = exit_code_for_exception(exc)
        LOG.error("FAIL clean: %s: %s", type(exc).__name__, exc)
        return code


__all__ = [
    "CLEAN_RESULT_MARKER",
    "build_contract",
    "build_rules",
    "resolve_context",
    "fingerprint_for",
    "parse_fetch_done",
    "run_clean",
]
