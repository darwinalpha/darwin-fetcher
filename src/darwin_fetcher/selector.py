#src/darwin_fetcher/selector.py
"""Select stage python tier (stage 1: multi-source merge).

Unit of work = one (clean_type, trade_date). The stage reads every clean
output that covers that trade date, normalises them to the clean contract's
column set, merges them into one trustworthy frame, writes
``data/select/{date}/{ct}/{ct}.parquet`` with a ``_manifest.json`` beside it,
and prints a machine-readable ``SELECT_RESULT`` line as its last stdout output.

Layering mirrors ``run_clean``: this module never reads or writes
``data/done`` -- select done records are wrapper-owned (a pure function of the
exit code plus the merge manifest). Which (date, ct) pairs need running is also
a wrapper/batch concern.

Two layers, one boundary:

* ``_enumerate_inputs`` / ``normalize_file`` are select-specific and stay here.
  They are about *where the clean outputs are* and *what shape they are in*;
  no library covers that, and the multi-file time-slice cache rule (never fall
  back to reading N symbol files) is a mechanism of this stage.
* intra-source and cross-source merging are **not** implemented here. Both are
  one call to ``darwin-merger``'s :class:`MergeEngine`, which was extracted
  from exactly this stage. One :class:`InputFrame` is submitted per input file,
  tagged with its source as ``source_id``; files of the same source share a
  lineage (that is the intra-source step) and different sources form
  independent lineages (that is the cross-source step).

Mechanism note -- arbitration semantics. old-fetch resolved a cross-source
conflict by *strict priority order* (first non-null source wins). darwin-merger
resolves it by *weighted evidence*: candidate value groups are ranked by
independent-lineage support, then by effective weight. The difference is
deliberate (user-approved): a value agreed on by several lower-priority sources
can outvote a lone high-priority source. ``selector.arbitration.source_priority`` is
therefore read as a *weight ladder* rather than a hard order -- see
``_source_weights``.

Two stages, routed by contract. A clean type whose ``selector.select_type``
declaration carries ``depends_on`` is a *derived* type and runs the derive tier (the
derive engine in :mod:`.derive`); everything else runs stage 1 (multi-source
merge). ``--stage``, when passed, must match the contract-derived stage.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from darwin_merger import (
    InputFrame,
    MergeContract,
    MergeEngine,
    MergeOptions,
    MergePolicy,
    MergeRequest,
    Tolerance,
)
from darwin_merger import MergeError as MergerError

from . import config
from . import derive as derive_stage
from .constants import (
    EXIT_CONFIG,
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
    UnsupportedError,
    exit_code_for_exception,
)
from .logconfig import ensure_business_logging, get_logger
from .writer import atomic_write_json, hash_data_file, write_parquet_atomic

LOG = get_logger(__name__)

# Machine-readable last-stdout line, mirroring the clean/fetch wrapper contract:
#   SELECT_RESULT <tab> <exit> <tab> <unit> <tab> <outputs_json>
SELECT_RESULT_MARKER = "SELECT_RESULT"

#: Manifest schema of this stage, following old-fetch's select manifest v2.
MANIFEST_SCHEMA_VERSION = 2

_MARKER_NAME = "_slice.json"
_MARKER_CACHE_MAX = 64


class SelectConfigError(ConfigError):
    """Invalid select configuration (unknown clean type, bad contract)."""


# ============================================================== paths


def _base_dir(root: Path, configured: Any, config_key: str) -> Path:
    """Resolve a configured data-tree directory against the project root."""
    if not configured:
        raise SelectConfigError(f"{config_key} is not configured")
    path = Path(str(configured))
    return path if path.is_absolute() else root / path


def _clean_base(root: Path) -> Path:
    return _base_dir(
        root,
        config.clean_storage_config().get("base_dir"),
        "cleaner.storage.base_dir",
    )


def _select_base(root: Path) -> Path:
    return _base_dir(
        root,
        config.select_storage_config().get("base_dir"),
        "selector.storage.base_dir",
    )


def _cache_base(root: Path) -> Path:
    return _base_dir(
        root,
        config.select_storage_config().get("cache_dir"),
        "selector.storage.cache_dir",
    )


def _compact_date(value: str) -> str:
    """2026-09-30 / 2026/09/30 -> 20260930."""
    return str(value).replace("-", "").replace("/", "").strip()


# ============================================================== contract


def _load_contract(clean_type: str) -> Dict[str, Any]:
    """Return the select contract view of one clean type.

    The select stage consumes four things from the clean contract: the output
    column set, the sort spec (whose keys are the row-identity columns, hence
    the merge keys), the per-field type names and the ``base.types`` table
    those names resolve against (which decides the dtype normalisation).
    Raises SelectConfigError when the contract is unusable.
    """
    cfg = config.select_contract(clean_type)
    if not cfg:
        available = ", ".join(config.list_select_types()) or "(none)"
        raise SelectConfigError(
            f"unknown clean type '{clean_type}'; available: {available}"
        )

    output = [str(name) for name in (cfg.get("output") or [])]
    if not output:
        raise SelectConfigError(f"{clean_type}: contract has no output columns")

    sort_raw = cfg.get("sort") or {}
    if not isinstance(sort_raw, dict) or not sort_raw:
        raise SelectConfigError(
            f"{clean_type}: contract has no sort, so the merge row key is unknown"
        )
    keys = [str(name) for name in sort_raw]
    missing = [key for key in keys if key not in output]
    if missing:
        raise SelectConfigError(
            f"{clean_type}: sort keys not present in output: {missing}"
        )

    return {
        "output": output,
        "sort": sort_raw,
        "keys": keys,
        "fields": cfg.get("fields") or {},
        # The type table the field type names resolve against.
        "types": cfg.get("types") or {},
    }


def _source_weights() -> Dict[str, float]:
    """Map ``selector.arbitration.source_priority`` onto a weight ladder.

    The library arbitrates by effective weight, so a bare priority list has to
    be expressed as numbers to keep its intent: the first entry gets the
    highest weight, the last the lowest. ``selector.arbitration.weights``
    overrides individual sources; any source absent from both lists weighs 1.0.
    """
    priority = config.select_source_priority()
    weights: Dict[str, float] = {}
    count = len(priority)
    for rank, name in enumerate(priority):
        weights[name] = float(count - rank)
    weights.update(config.select_source_weights())
    return weights


def _build_policy(clean_type: str) -> MergePolicy:
    """Build the merge policy from ``selector.json``.

    Every knob comes from ``selector.arbitration``; unset knobs are omitted so
    darwin-merger's own defaults apply. The library validates the numeric
    ranges (``intra_penalty`` in (0, 1], consensus threshold >= 2).
    """
    tolerance = config.select_tolerance()
    kwargs: Dict[str, Any] = {}
    if tolerance:
        kwargs["tolerance"] = Tolerance(
            abs=float(tolerance.get("abs", Tolerance().abs)),
            rel=float(tolerance.get("rel", Tolerance().rel)),
        )
    on_conflict = config.select_on_conflict()
    if on_conflict:
        kwargs["on_conflict"] = on_conflict
    intra_penalty = config.select_intra_penalty()
    if intra_penalty is not None:
        kwargs["intra_penalty"] = intra_penalty
    min_lineages = config.select_min_lineages_for_consensus()
    if min_lineages is not None:
        kwargs["min_lineages_for_consensus"] = min_lineages
    return MergePolicy(**kwargs)


# ============================================================== step 0: inputs


def _classify_cat(date_key: str, stem: str) -> str:
    """Classify a clean directory by shape: hist / daily / single.

    A range directory (contains ``_``) is hist; a day directory whose file stem
    is the day itself is a daily cross-section; anything else is a per-symbol
    single file.
    """
    if "_" in date_key:
        return "hist"
    if len(date_key) == 8 and date_key.isdigit():
        return "daily" if stem == date_key else "single"
    return "single"


def _date_key_covers(date_key: str, trade_date: str) -> bool:
    """Whether a date_key directory's range contains the trade date."""
    if "_" in date_key:
        start, _, end = date_key.partition("_")
        return start <= trade_date <= end
    return date_key == trade_date


def new_cache_stats() -> Dict[str, Any]:
    """Cache counters, written into the manifest so a run is auditable."""
    return {
        "hit": 0,  # served by the time-slice cache
        "single": 0,  # directory holds exactly one parquet: read it directly
        "no_date": 0,  # cache is complete but has no row for this date
        # "<source>/<date_key>" that has never been sliced: the fetch group is
        # still running (or was never walked to the end). Not an error -- hist
        # is a validation input, so select proceeds with whatever else covers
        # the date and re-runs by itself once the slice cache appears.
        "unsliced": [],
        "unusable": [],  # cache present but broken -> exit 7
    }


# _slice.json parse cache: one directory is read at most once per process, and
# a re-sliced directory invalidates its entry through the mtime in the key.
_MARKER_CACHE: Dict[str, Dict[str, Any]] = {}


def _load_marker(marker: Path) -> Optional[Dict[str, Any]]:
    try:
        stamp = marker.stat().st_mtime_ns
    except OSError:
        return None
    key = f"{marker}|{stamp}"
    cached = _MARKER_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        LOG.warning("unreadable slice marker %s: %s", marker, exc)
        return None
    if not isinstance(data, dict):
        return None
    if len(_MARKER_CACHE) >= _MARKER_CACHE_MAX:
        _MARKER_CACHE.clear()
    _MARKER_CACHE[key] = data
    return data


def _single_file(directory: Path) -> Optional[Path]:
    """Return the only parquet in a directory, or None when there are 0 or >=2.

    The glob is a lazy iterator, so a directory holding thousands of symbols is
    rejected after the second entry -- the scan costs nothing.
    """
    only: Optional[Path] = None
    for path in directory.glob("*.parquet"):
        if not path.is_file():
            continue
        if only is not None:
            return None
        only = path
    return only


def _cache_lookup(
    cache_dir: Path, trade_date: str, stats: Dict[str, Any]
) -> Tuple[str, Optional[Path]]:
    """Decide whether the time-slice cache can serve one directory (O(1)).

    Freshness is deliberately *not* judged here. It is the exclusive job of
    ``slice_hist.sh``, which walks ``data/clean`` before the batch runs and
    re-slices any directory whose newest file is newer than the marker. Judging
    freshness here would mean stat-ing every file in the directory -- putting
    back exactly the I/O the cache exists to remove. So this is a pure O(1)
    presence check: marker present, date registered, day file present.

    Two different "no" answers, deliberately kept apart:

    * ``unsliced`` -- there is no marker at all. The fetch group has not been
      walked to its end yet, which is the *normal* state during a backfill.
      The directory is excluded and the date still selects from whatever else
      covers it; when the slice cache appears the input fingerprint changes and
      select re-runs on its own.
    * ``unusable`` -- a marker exists but is broken (unreadable, or the day file
      it registers is gone). That is corruption, not progress, and the caller
      turns it into exit 7.

    Returns ``(state, path)`` with state in ``hit`` / ``no_date`` / ``unsliced``
    / ``unusable``.
    """
    tag = f"{cache_dir.parent.name}/{cache_dir.name}"
    marker = cache_dir / _MARKER_NAME
    if not marker.exists():
        # Never sliced: the fetch group has not reached its tail yet. Expected
        # while a hist backfill runs, so exclude the directory and keep going.
        stats["unsliced"].append(tag)
        return "unsliced", None

    meta = _load_marker(marker)
    if meta is None:
        stats["unusable"].append(tag)
        return "unusable", None

    rows_by_date = meta.get("rows_by_date")
    if not isinstance(rows_by_date, dict):
        stats["unusable"].append(tag)
        return "unusable", None

    if trade_date not in rows_by_date:
        # The marker enumerates every date that was sliced, so an absent date
        # means the directory genuinely has no data for it -- not an error.
        stats["no_date"] += 1
        return "no_date", None

    day_file = cache_dir / f"{trade_date}.parquet"
    if not day_file.exists():
        # Registered but gone: the cache was tampered with.
        stats["unusable"].append(tag)
        return "unusable", None

    return "hit", day_file


def _enumerate_inputs(
    clean_type: str,
    trade_date: str,
    clean_base: Path,
    cache_base: Path,
    stats: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """List the clean outputs covering ``trade_date``, cache-only.

    Directory-level pruning: only ``{source}/{date_key}`` directories whose
    range covers the date are considered at all. A directory holding a single
    parquet is read directly (one I/O, no slicing needed); a multi-file
    directory must be served by the time-slice cache, and one that cannot be is
    recorded under ``unusable`` so the caller fails with exit 7 instead of
    silently degrading into N symbol reads.
    """
    root = clean_base / clean_type
    if not root.is_dir():
        return []
    cache_root = cache_base / clean_type

    inputs: List[Dict[str, Any]] = []
    for src_dir in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name):
        source = src_dir.name
        for dk_dir in sorted(
            (p for p in src_dir.iterdir() if p.is_dir()), key=lambda p: p.name
        ):
            date_key = dk_dir.name
            if not _date_key_covers(date_key, trade_date):
                continue

            only = _single_file(dk_dir)
            if only is not None:
                stats["single"] += 1
                inputs.append(
                    {
                        "source": source,
                        "cat": _classify_cat(date_key, only.stem),
                        "date_key": date_key,
                        "path": only,
                    }
                )
                continue

            state, path = _cache_lookup(
                cache_root / source / date_key, trade_date, stats
            )
            if state == "hit" and path is not None:
                stats["hit"] += 1
                inputs.append(
                    {"source": source, "cat": "cache", "date_key": date_key, "path": path}
                )

    if stats.get("unsliced"):
        LOG.warning(
            "EXCLUDED %s @ %s: %d (source/date_key) director%s not sliced yet "
            "(fetch group incomplete) -- select continues with %d input(s); "
            "it will re-run once the slice cache appears",
            clean_type,
            trade_date,
            len(stats["unsliced"]),
            "y is" if len(stats["unsliced"]) == 1 else "ies are",
            len(inputs),
            extra={"unsliced": stats["unsliced"][:5]},
        )
    inputs.sort(key=lambda item: str(item["path"]))
    return inputs


# ============================================================== step 1: normalize

_NUMERIC_DTYPES = {
    "int8",
    "int16",
    "int32",
    "int64",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "float16",
    "float32",
    "float64",
    "Int8",
    "Int16",
    "Int32",
    "Int64",
    "UInt8",
    "UInt16",
    "UInt32",
    "UInt64",
    "Float32",
    "Float64",
    "bool",
}


def _classify_dtype(dtype: Any) -> str:
    text = str(dtype)
    if text.startswith("string") or text in ("object", "str"):
        return "string"
    if text in _NUMERIC_DTYPES:
        return "numeric"
    return "other"


def _normalize_trade_date(series: pd.Series) -> pd.Series:
    """Normalise trade_date to compact ``YYYYMMDD`` strings.

    Converts datetime64 through strftime and everything else through a
    string de-hyphenation, so both date encodings seen in clean outputs
    compare equal against the requested trade date.
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        return series.dt.strftime("%Y%m%d")
    return series.astype("object").astype(str).str.replace("-", "", regex=False)


def _align_columns(
    frame: pd.DataFrame, output: List[str], warnings: List[str]
) -> pd.DataFrame:
    """Align to the contract's output columns; a missing column becomes NA."""
    out = pd.DataFrame(index=frame.index)
    for column in output:
        if column in frame.columns:
            out[column] = frame[column]
        else:
            out[column] = pd.NA
            warnings.append(f"missing column {column} (filled with NA)")
    return out


def _unify_dtypes(
    frame: pd.DataFrame, contract: Dict[str, Any], warnings: List[str]
) -> pd.DataFrame:
    """Coerce each column to the dtype its contract type declares.

    The converter comes from ``contract["types"][<field type>]`` -- the same
    ``base.types`` table the clean stage validated against -- so numeric,
    string and boolean columns agree across sources. A type the table does not
    define falls back to the field's own declaration, then to ``numeric``,
    which is the clean stage's own default for an undeclared type.
    """
    fields = contract["fields"]
    types = contract.get("types") or {}
    out = frame.copy()
    for column in contract["output"]:
        spec = fields.get(column) or {}
        type_name = str(spec.get("type", ""))
        type_def = types.get(type_name) or {}
        converter = str(
            type_def.get("converter") or spec.get("converter") or "numeric"
        )
        original = out[column].dtype
        original_class = _classify_dtype(original)

        if converter == "string":
            if original_class == "numeric":
                warnings.append(
                    f"{column}: converter=string but dtype={original} (coerced)"
                )
            out[column] = out[column].astype("string")
        elif converter == "numeric":
            non_null = int(out[column].notna().sum())
            converted = pd.to_numeric(out[column], errors="coerce")
            if non_null > 0 and int(converted.notna().sum()) < non_null * 0.5:
                warnings.append(
                    f"{column}: converter=numeric dropped "
                    f"{non_null - int(converted.notna().sum())}/{non_null} values"
                )
            if type_name == "boolean":
                out[column] = converted.round().astype("Int8")
            else:
                out[column] = converted.astype("float64")
        elif converter == "timestamp_ms":
            out[column] = pd.to_numeric(out[column], errors="coerce").astype("float64")
        else:
            warnings.append(f"{column}: unknown converter '{converter}', left as-is")
    return out


def normalize_file(
    inp: Dict[str, Any], trade_date: str, contract: Dict[str, Any]
) -> Tuple[Optional[pd.DataFrame], List[str]]:
    """Read one clean output, keep only ``trade_date``, align and coerce.

    Returns ``(frame, warnings)``; ``None`` means the file contributed nothing
    (unreadable, no trade_date column, or no row for the requested date).
    """
    warnings: List[str] = []
    needed = list(dict.fromkeys([*contract["output"], "trade_date"]))
    try:
        frame = pd.read_parquet(inp["path"], columns=needed)
    except Exception:
        # Column pruning fails when a clean output carries a different column
        # set; fall back to a full read and let the alignment report the gaps.
        try:
            frame = pd.read_parquet(inp["path"])
        except Exception as exc:  # noqa: BLE001 - a broken input is one warning
            LOG.warning("cannot read %s: %s", inp["path"], exc)
            return None, [f"read_failed: {inp['path']}: {exc}"]

    if "trade_date" not in frame.columns:
        LOG.warning("no trade_date column: %s", inp["path"])
        return None, [f"missing_trade_date: {inp['path']}"]

    try:
        mask = _normalize_trade_date(frame["trade_date"]) == trade_date
        frame = frame.loc[mask]
    except Exception as exc:  # noqa: BLE001 - a malformed column is one warning
        LOG.warning("cannot filter trade_date on %s: %s", inp["path"], exc)
        return None, [f"filter_failed: {inp['path']}: {exc}"]

    if frame.empty:
        return None, warnings

    frame = _align_columns(frame, contract["output"], warnings)
    frame = _unify_dtypes(frame, contract, warnings)
    return frame, warnings


# ============================================================== merge


def merge_inputs(
    per_file: List[Tuple[Dict[str, Any], pd.DataFrame]],
    contract: Dict[str, Any],
) -> Tuple[pd.DataFrame, Any]:
    """Merge normalised frames through darwin-merger. Returns ``(data, report)``.

    One :class:`InputFrame` per input file, each tagged with its source as
    ``source_id``: files of the same source collapse into one ``(row, field)``
    value per lineage (intra-source reduction, flagged when they disagree),
    and different sources form independent lineages that are then arbitrated
    by weighted evidence (cross-source).
    """
    weights = _source_weights()
    keys = list(contract["keys"])
    frames = []
    seen: Dict[str, int] = {}
    for inp, data in per_file:
        source = str(inp["source"])
        seen[source] = seen.get(source, 0) + 1
        frames.append(
            InputFrame(
                name=f"{source}#{seen[source]}",
                data=data,
                weight=weights.get(source, 1.0),
                source_id=source,
            )
        )

    request = MergeRequest(
        frames=tuple(frames),
        contract=MergeContract(
            name=str(contract.get("clean_type") or "select"),
            keys=tuple(keys),
            columns=tuple(contract["output"]),
        ),
        policy=_build_policy(str(contract.get("clean_type") or "")),
        options=MergeOptions(
            confidence_column="_confidence",
            warn_on_missing_column=True,
            # The stage sorts by its own contract below, so the library's
            # key sort is redundant work.
            sort_by_keys=False,
        ),
    )
    result = MergeEngine().merge(request)
    return result.data, result.report


# ============================================================== manifest


def _split_warnings(warnings: List[str]) -> Tuple[List[str], List[str]]:
    dtype: List[str] = []
    other: List[str] = []
    for item in warnings:
        (dtype if "converter=" in item or "dtype=" in item else other).append(item)
    return dtype, other


def build_manifest(
    *,
    trade_date: str,
    clean_type: str,
    inputs: List[Dict[str, Any]],
    cache_stats: Dict[str, Any],
    df: pd.DataFrame,
    report: Any,
    warnings: List[str],
    fingerprint: str,
) -> Dict[str, Any]:
    """Assemble the select manifest from the merge report plus the input list.

    Field names follow old-fetch's select manifest (schema_version 2) so a
    reader of either tree sees the same keys; the extra ``merge`` block exposes
    the library's full audit report (confidence distribution, duplicate counts,
    lineage counts, the library's own fingerprint) without flattening it.
    """
    report_dict = report.to_dict()
    field_source_usage = report_dict.get("field_source_usage") or {}
    # Convenience field mirroring old-fetch: the source distribution of close,
    # or of the first field that has any usage.
    convenience: Dict[str, int] = {}
    if "close" in field_source_usage:
        convenience = dict(field_source_usage["close"])
    else:
        for usage in field_source_usage.values():
            if usage:
                convenience = dict(usage)
                break

    dtype_warnings, other_warnings = _split_warnings(warnings)
    merged_warnings = list(other_warnings) + list(report_dict.get("warnings") or [])

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "trade_date": trade_date,
        "clean_type": clean_type,
        "status": "present",
        "rows": int(len(df)),
        "sources": convenience,
        "source_rows": dict(report_dict.get("frame_rows") or {}),
        "source_unique_rows": dict(report_dict.get("frame_unique_rows") or {}),
        "field_source_usage": {
            field: dict(usage) for field, usage in field_source_usage.items()
        },
        "conflicts": {
            field: dict(info) for field, info in (report_dict.get("conflicts") or {}).items()
        },
        "consensus": dict(report_dict.get("consensus") or {}),
        "intra_source_inconsistent": {
            source: dict(fields)
            for source, fields in (report_dict.get("intra_conflicts") or {}).items()
        },
        "dtype_warnings": dtype_warnings,
        "warnings": merged_warnings,
        "inputs": [
            {
                "source": item["source"],
                "cat": item["cat"],
                "date_key": item["date_key"],
                "path": _relative_to_root(item["path"]),
            }
            for item in inputs
        ],
        "cache": {
            "hit": int(cache_stats.get("hit", 0)),
            "single": int(cache_stats.get("single", 0)),
            "no_date": int(cache_stats.get("no_date", 0)),
            "unusable": list(cache_stats.get("unusable") or []),
        },
        "input_fingerprint": fingerprint,
        "merge": {
            "on_conflict": config.select_on_conflict(),
            "confidence_column": "_confidence",
            "confidence_counts": dict(report_dict.get("confidence_counts") or {}),
            "duplicates_removed": dict(report_dict.get("duplicates_removed") or {}),
            "lineage_count": {
                field: dict(info)
                for field, info in (report_dict.get("lineage_count") or {}).items()
            },
            "fingerprint": report_dict.get("fingerprint", ""),
        },
    }


def _relative_to_root(path: Path) -> str:
    """Render a path relative to the project root when it is inside it."""
    try:
        return Path(path).resolve().relative_to(_ROOT[0]).as_posix()
    except (ValueError, IndexError, OSError):
        return str(path)


#: Holds the run's project root so path rendering stays a pure function.
_ROOT: List[Path] = [Path(".")]


def _input_fingerprint(inputs: List[Dict[str, Any]]) -> str:
    """sha256 over (source, cat, date_key, path, mtime, size) of every input.

    The batch uses this to tell "clean moved but select did not follow" apart
    from "nothing changed".
    """
    rows = []
    for item in sorted(inputs, key=lambda entry: str(entry["path"])):
        try:
            stat = item["path"].stat()
            stamp, size = int(stat.st_mtime), int(stat.st_size)
        except OSError:
            stamp = size = 0
        rows.append(
            f"{item['source']}\t{item['cat']}\t{item['date_key']}\t"
            f"{_relative_to_root(item['path'])}\t{stamp}\t{size}"
        )
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


# Statistical equivalence tolerances, ported from old-fetch's
# src/darwin_fetch/utils/values.py: an A-share tick (0.01) and a 1e-4 relative
# tolerance for large integers (volume/amount) whose float tails wobble.
_TICK_SIZE = 0.01
_REL_TOL = 1e-4


def _df_equal(old: pd.DataFrame, new: pd.DataFrame) -> bool:
    """Result equivalence: same schema/order, then row diff within tolerance.

    Steps (see HANDOFF §15.19):
      1. columns AND their order, and row count, must match -- a column
         reorder would otherwise make every row look different;
      2. if key columns exist (symbol / trade_date), their order must match;
         a reorder is a change (we do not silently sort results);
      3. diff the frames; numeric differences inside the two-level tolerance
         count as equal, NA positions must agree, other types compare strictly.
    Any comparison fault is conservative -> "changed" (write and propagate).
    """
    try:
        if list(old.columns) != list(new.columns) or len(old) != len(new):
            return False
        keys = [column for column in ("symbol", "trade_date") if column in old.columns]
        if keys and not old[keys].equals(new[keys]):
            return False

        for column in old.columns:
            left, right = old[column], new[column]
            na_l, na_r = pd.isna(left), pd.isna(right)
            if not na_l.equals(na_r):
                return False
            if pd.api.types.is_numeric_dtype(left) and pd.api.types.is_numeric_dtype(right):
                a = left.to_numpy(dtype="float64", na_value=float("nan"))
                b = right.to_numpy(dtype="float64", na_value=float("nan"))
                present = ~(np.isnan(a) | np.isnan(b))
                if present.any():
                    diff = np.abs(a[present] - b[present])
                    denom = np.maximum(np.abs(a[present]), np.abs(b[present]))
                    rel = np.divide(
                        diff, denom, out=np.zeros_like(diff), where=denom > 0
                    )
                    bad = (diff > _TICK_SIZE) & (rel > _REL_TOL)
                    if bad.any():
                        return False
            else:
                if not left.equals(right):
                    return False
        return True
    except Exception:  # noqa: BLE001 - a fault means "changed", never swallow
        return False


# ============================================================== write


def _sort_for_output(frame: pd.DataFrame, sort_spec: Dict[str, str]) -> pd.DataFrame:
    """Sort by the contract's sort spec, skipping columns not in the frame."""
    by = [name for name in sort_spec if name in frame.columns]
    if not by:
        return frame
    ascending = [str(sort_spec[name]).lower() != "descending" for name in by]
    return frame.sort_values(by=by, ascending=ascending, kind="stable").reset_index(
        drop=True
    )


# ============================================================== derive tier


def _deps_fingerprint(deps_info: Dict[str, Dict[str, Any]], root: Path) -> str:
    """sha256 over sorted (key, path, mtime, size) of every dep file.

    The derive analogue of the select input fingerprint (mirrors old-fetch's
    ``_compute_deps_fingerprint``): it lets the batch tell "a select dependency
    moved" apart from "nothing changed". Missing dep files weigh in with zeros.
    """
    rows = []
    for key in sorted(deps_info):
        info = deps_info.get(key) or {}
        rel = str(info.get("path") or "")
        stamp = size = 0
        if rel:
            path = Path(rel)
            if not path.is_absolute():
                path = root / path
            try:
                stat = path.stat()
                stamp, size = int(stat.st_mtime), int(stat.st_size)
            except OSError:
                pass
        rows.append(f"{key}\t{rel}\t{stamp}\t{size}")
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def _run_derive(
    *,
    root: Path,
    clean_type: str,
    trade_date: str,
    output_path: Path,
    manifest_path: Path,
    overwrite: bool,
    check: bool,
    no_equivalence_check: bool = False,
) -> int:
    """Derive one (derived_clean_type, trade_date) unit. Prints SELECT_RESULT.

    Exceptions propagate to run_select's except-chain, so the exit-code
    protocol (2 config / 6 exists) is the caller's, not duplicated here.
    """
    contract = dict(config.derive_contract(clean_type))
    contract["clean_type"] = clean_type

    if output_path.exists() and not overwrite and not check:
        raise ExistsError(f"output already exists: {_relative_to_root(output_path)}")

    if check:
        # --check derive: show depends_on + formulas + paths, no derive run
        # (mirrors old-fetch's _run_derive check branch).
        fields_cfg = contract.get("fields") or {}
        print(
            json.dumps(
                {
                    "trade_date": trade_date,
                    "clean_type": clean_type,
                    "stage": 2,
                    "is_derived": True,
                    "output_path": _relative_to_root(output_path),
                    "manifest_path": _relative_to_root(manifest_path),
                    "output_exists": output_path.exists(),
                    "depends_on": contract.get("depends_on") or [],
                    "fields_formula": {
                        name: spec["formula"]
                        for name, spec in fields_cfg.items()
                        if isinstance(spec, dict) and spec.get("formula")
                    },
                    "expect_zero": {
                        name: spec["expect_zero"]
                        for name, spec in fields_cfg.items()
                        if isinstance(spec, dict) and spec.get("expect_zero")
                    },
                    "first_row_policy": str(
                        contract.get("first_row_policy") or "keep_with_flag"
                    ),
                    "on_prev_missing": str(contract.get("on_prev_missing") or "skip"),
                    "expected_columns": list(contract.get("output") or []),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return EXIT_OK

    dr = derive_stage.derive(contract, trade_date, _select_base(root))
    fingerprint = _deps_fingerprint(dr.deps_info, root)

    # Sort exactly like stage 1: old-fetch sorts inside _write_all, shared by
    # both stages, so the output ordering contract does not depend on stage.
    frame = _sort_for_output(dr.df, contract.get("sort") or {})

    manifest = derive_stage.build_derive_manifest(
        trade_date=trade_date,
        clean_type=clean_type,
        df=frame,
        deps_info=dr.deps_info,
        formula_map=dr.formula_map,
        expect_zero_map=dr.expect_zero_map,
        first_row_policy=dr.first_row_policy,
        on_prev_missing=dr.on_prev_missing,
        consistency=dr.consistency,
        warnings=dr.warnings,
    )

    # Same result-comparison suppression as stage 1: an identical output does
    # not replace the parquet nor rewrite the manifest.
    changed = True
    old_frame: Optional[pd.DataFrame] = None
    if output_path.exists():
        try:
            old_frame = pd.read_parquet(output_path)
        except Exception as exc:  # noqa: BLE001 - unreadable means "no old"
            LOG.warning("cannot read existing output (treating as absent): %s", exc)
            old_frame = None

    if not no_equivalence_check and old_frame is not None and _df_equal(old_frame, frame):
        changed = False
        LOG.info(
            "output unchanged (update suppressed): %s", _relative_to_root(output_path)
        )
    else:
        write_parquet_atomic(frame, output_path)
        atomic_write_json(manifest_path, manifest)

    data_hash, data_size = (
        hash_data_file(output_path) if output_path.exists() else ("", 0)
    )

    outputs = [
        {
            "clean_type": clean_type,
            "path": _relative_to_root(output_path),
            "manifest_path": _relative_to_root(manifest_path),
            "rows": int(len(frame)),
            "columns": list(frame.columns),
            "changed": changed,
            "empty": bool(frame.empty),
            "data_hash": data_hash,
            "data_size_bytes": data_size,
            "input_fingerprint": fingerprint,
            "stage": 2,
        }
    ]

    print(
        "\t".join(
            [
                SELECT_RESULT_MARKER,
                str(EXIT_OK),
                f"{clean_type}@{trade_date}",
                json.dumps(outputs, ensure_ascii=False),
            ]
        )
    )
    LOG.info(
        "derive %s@%s: rows=%d changed=%s deps=%d",
        clean_type,
        trade_date,
        len(frame),
        changed,
        len(dr.deps_info),
    )
    return EXIT_OK


# ============================================================== run_select


def run_select(args: Dict[str, Any]) -> int:
    """Merge one (clean_type, trade_date) unit. Returns a select-stage exit code."""
    started = datetime.now(timezone.utc)
    ensure_business_logging("select")

    if args.get("list-types"):
        for name in config.list_select_types():
            cfg = config.select_contract(name)
            print(f"{name}\t{cfg.get('help', '') if cfg else ''}")
        return EXIT_OK

    clean_type = str(args.get("clean-type") or "")
    raw_date = str(args.get("date") or "")
    if not clean_type:
        LOG.error("--clean-type is required")
        return EXIT_CONFIG
    if not raw_date:
        LOG.error("--date is required")
        return EXIT_CONFIG

    trade_date = _compact_date(raw_date)
    if not (len(trade_date) == 8 and trade_date.isdigit()):
        LOG.error("--date must be YYYYMMDD or YYYY-MM-DD, got %r", raw_date)
        return EXIT_CONFIG

    root = Path(args.get("root") or Path.cwd()).resolve()
    _ROOT[0] = root
    overwrite = bool(args.get("overwrite"))
    check = bool(args.get("check"))

    # Stage is contract-driven, mirroring old-fetch's selector: a clean type
    # whose derive declaration carries depends_on is a derived type;
    # everything else is a merge type (stage 1). --stage, when passed, must
    # agree with the contract, else the unit is mis-declared.
    derive_cfg = config.derive_contract(clean_type)
    is_derived = bool(derive_cfg.get("depends_on"))
    actual_stage = 2 if is_derived else 1
    stage = args.get("stage")
    if stage is not None and int(stage) != actual_stage:
        LOG.error(
            "--stage %s does not match the contract for %s (stage %d)",
            stage,
            clean_type,
            actual_stage,
        )
        return EXIT_CONFIG

    output_dir = _select_base(root) / trade_date / clean_type
    output_path = output_dir / f"{clean_type}.parquet"
    manifest_arg = args.get("manifest")
    manifest_path = (
        Path(str(manifest_arg))
        if manifest_arg
        else output_dir / "_manifest.json"
    )
    if not manifest_path.is_absolute():
        manifest_path = root / manifest_path

    try:
        if clean_type in config.select_excluded_clean_types():
            raise SelectConfigError(
                f"{clean_type} is excluded from select "
                f"(selector.filters.exclude_clean_types): it is not consumed per trade "
                f"date, so select refuses it"
            )

        if is_derived:
            return _run_derive(
                root=root,
                clean_type=clean_type,
                trade_date=trade_date,
                output_path=output_path,
                manifest_path=manifest_path,
                overwrite=overwrite,
                check=check,
                no_equivalence_check=bool(args.get("no-equivalence-check")),
            )

        contract = _load_contract(clean_type)
        contract["clean_type"] = clean_type

        cache_stats = new_cache_stats()
        inputs = _enumerate_inputs(
            clean_type, trade_date, _clean_base(root), _cache_base(root), cache_stats
        )

        unusable = cache_stats.get("unusable") or []
        if unusable:
            sample = ", ".join(str(item) for item in unusable[:5])
            more = "" if len(unusable) <= 5 else f" and {len(unusable)} more"
            raise UnsupportedError(
                f"{clean_type} @ {trade_date}: {len(unusable)} (source/date_key) "
                f"directories have no usable time-slice cache: {sample}{more} "
                f"-- run scripts/utils/slice_hist.sh first"
            )
        if not inputs:
            raise SkipError(
                f"{clean_type} @ {trade_date}: no clean data covers this date"
            )

        if output_path.exists() and not overwrite and not check:
            raise ExistsError(f"output already exists: {_relative_to_root(output_path)}")

        if check:
            print(
                json.dumps(
                    {
                        "trade_date": trade_date,
                        "clean_type": clean_type,
                        "stage": 1,
                        "is_derived": False,
                        "output_path": _relative_to_root(output_path),
                        "manifest_path": _relative_to_root(manifest_path),
                        "output_exists": output_path.exists(),
                        "inputs": [
                            {
                                "source": item["source"],
                                "cat": item["cat"],
                                "path": _relative_to_root(item["path"]),
                            }
                            for item in inputs
                        ],
                        "cache": {
                            "hit": int(cache_stats.get("hit", 0)),
                            "single": int(cache_stats.get("single", 0)),
                            "no_date": int(cache_stats.get("no_date", 0)),
                            "unusable": list(cache_stats.get("unusable") or []),
                        },
                        "expected_columns": list(contract["output"]) + ["_confidence"],
                        "source_priority": config.select_source_priority(),
                        "on_conflict": config.select_on_conflict(),
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return EXIT_OK

        # Step 1: normalise every input file, grouping by source.
        per_file: List[Tuple[Dict[str, Any], pd.DataFrame]] = []
        warnings: List[str] = []
        for inp in inputs:
            frame, file_warnings = normalize_file(inp, trade_date, contract)
            warnings.extend(file_warnings)
            if frame is not None and not frame.empty:
                per_file.append((inp, frame))

        if not per_file:
            raise SkipError(
                f"{clean_type} @ {trade_date}: no rows left after normalisation"
            )

        # Steps 2 and 3: intra-source and cross-source merge, one library call.
        merged, report = merge_inputs(per_file, contract)

        merged = _sort_for_output(merged, contract["sort"])
        fingerprint = _input_fingerprint(inputs)

        manifest = build_manifest(
            trade_date=trade_date,
            clean_type=clean_type,
            inputs=inputs,
            cache_stats=cache_stats,
            df=merged,
            report=report,
            warnings=warnings,
            fingerprint=fingerprint,
        )

        # Result-comparison suppression: an identical output does not replace
        # the parquet nor rewrite the manifest, so a re-run cannot bump mtimes
        # downstream for nothing.
        changed = True
        old_frame: Optional[pd.DataFrame] = None
        if output_path.exists():
            try:
                old_frame = pd.read_parquet(output_path)
            except Exception as exc:  # noqa: BLE001 - unreadable means "no old"
                LOG.warning("cannot read existing output (treating as absent): %s", exc)
                old_frame = None

        if not args.get("no-equivalence-check") and old_frame is not None and _df_equal(old_frame, merged):
            changed = False
            LOG.info("output unchanged (update suppressed): %s", _relative_to_root(output_path))
        else:
            write_parquet_atomic(merged, output_path)
            atomic_write_json(manifest_path, manifest)

        data_hash, data_size = (
            hash_data_file(output_path) if output_path.exists() else ("", 0)
        )

        outputs = [
            {
                "clean_type": clean_type,
                "path": _relative_to_root(output_path),
                "manifest_path": _relative_to_root(manifest_path),
                "rows": int(len(merged)),
                "columns": list(merged.columns),
                "changed": changed,
                "empty": bool(merged.empty),
                "data_hash": data_hash,
                "data_size_bytes": data_size,
                "input_fingerprint": fingerprint,
            }
        ]

        print(
            "\t".join(
                [
                    SELECT_RESULT_MARKER,
                    str(EXIT_OK),
                    f"{clean_type}@{trade_date}",
                    json.dumps(outputs, ensure_ascii=False),
                ]
            )
        )
        LOG.info(
            "select %s@%s: rows=%d changed=%s inputs=%d",
            clean_type,
            trade_date,
            len(merged),
            changed,
            len(inputs),
        )
        return EXIT_OK

    except SkipError as exc:
        LOG.warning("SKIP select: %s", exc)
        return EXIT_SKIP
    except ConfigError as exc:
        LOG.error("CONFIG select: %s", exc)
        return EXIT_CONFIG
    except UnsupportedError as exc:
        LOG.error("UNSUPPORTED select: %s", exc)
        return EXIT_UNSUPPORTED
    except KeyboardInterrupt:
        LOG.warning("INTERRUPT select: KeyboardInterrupt")
        return EXIT_INTERRUPTED
    except (FetchError, MergerError) as exc:
        LOG.error("FAIL select: %s: %s", type(exc).__name__, exc)
        return exit_code_for_exception(exc) if isinstance(exc, FetchError) else 1
    except Exception as exc:  # noqa: BLE001 - mapped to the select exit-code protocol
        LOG.error("FAIL select: %s: %s", type(exc).__name__, exc)
        return exit_code_for_exception(exc)


__all__ = [
    "SELECT_RESULT_MARKER",
    "MANIFEST_SCHEMA_VERSION",
    "SelectConfigError",
    "build_manifest",
    "merge_inputs",
    "new_cache_stats",
    "normalize_file",
    "run_select",
]
