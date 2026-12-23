#!/usr/bin/env python
"""Migrate old-layout raw parquet files into the new darwin-fetcher data tree.

The old fetcher wrote ``{raw}/{source}/{path_dir}/{filename}.parquet`` where
``path_dir`` embedded the type and (for daily) the *year*; the new fetcher
writes ``{raw}/{source}/{type}/{date_c}/{date_c}.parquet``.  Rather than
re-downloading 30 GB, this script copies each existing parquet to the path the
*new* engine resolves, writes a minimal new-contract manifest beside it, then
invokes ``fetch_wrapper.sh`` so the engine's own exit-6 path backfills the fetch
done record and emits the clean event.

Design contract (matches the user-approved plan):

1. Unknown type -> warn and skip.  After mapping old->new type, the new type
   must exist in ``config.list_types(new_source)``; otherwise the unit is
   reported under ``unmapped_type`` and never copied.
2. Copy then wrapper, per unit.  Immediately after each atomic copy+manifest a
   ``fetch_wrapper.sh`` call runs; the python tier sees the existing parquet
   (exists -> exit 6) and ``lib/done.sh`` verifies the manifest and writes
   ``done.`` + emits the clean event.  Full engine contract, no reimplementation.
3. Minimal manifest.  Only the fields the new pipeline actually reads are
   written; old-only fields are dropped.  No re-serialization of the parquet.
4. ``--limit`` caps the number of units processed (small-batch validation) and
   ``--scan`` prints the first 10 conversions without touching disk.
5. Final statistics are emitted through try/finally: normal end, dry-run,
   ``--scan``, Ctrl-C and unexpected exceptions all print the same summary.
   It reports total old files, convertible / already-converted / planned /
   completed counts.  Files that cannot be converted are aggregated by reason
   and source/type (with the reason spelled out), never one line per file.

Clean stage: exactly like ``fetch_batch.sh``, the wrapper's exit-6 backfill
writes ``done.`` and emits a fetch-done event because this script exports
``DFX_EVENT_QUEUE_DIR`` (default ``<root>/run/queue/fetch-done``).  The queue is
drained incrementally every ``--clean-every N`` units (default 10) via
``clean_consumer.sh``, plus a final sweep, so migrated units reach clean promptly
and the pending-event peak stays bounded.  ``--no-clean`` restores the old
fetch-only behaviour (no event, no drain); ``clean_batch.sh`` remains the
reconciliation backstop.

Engine prerequisite: the exists gate runs before the mindate gate in
``fetcher.py`` (see ``test_existing_file_wins_over_mindate``).  That guarantees
an already-materialised old parquet resolves to exit 6 + ``done.`` instead of a
mindate ``skip.``, which is what lets migrated data reach clean.

Idempotency / resumability (daily re-runs while old data is still downloading):

  * skip judgement = a terminal fetch done record for the unit
    (``done.``/``empty.``/``skip.`` prefix), checked before any copy;
  * if the raw parquet already exists at the new path with a valid success
    manifest, the unit is also treated as done (copy is safe to repeat);
  * sources are scanned fresh every run, so newly downloaded old files enter
    naturally on the next daily pass.

Usage (``--root`` defaults to ``/opt/darwin`` when that directory exists, else
the current directory; ``--old-root`` defaults to ``<root>/data/old``)::

    # scan only (no writes): final summary; add --preview for the first 10 lines
    python scripts/utils/migrate_old_data.py --scan
    python scripts/utils/migrate_old_data.py --scan --preview

    # copy at most 20 units and verify the engine path end to end
    python scripts/utils/migrate_old_data.py --apply --limit 20

    # full migration (tufile excluded; disabled types ignored)
    python scripts/utils/migrate_old_data.py --apply

Type mapping is configurable via ``--type-map FILE`` (JSON:
``{"<source>": {"<old_type>": "<new_type>"}}``).  Built-in defaults cover the
known renames (stock_basic_daily->stock_fundamentals_daily,
gold_sge_daily->gold_daily, ...).  Same-name types pass through.  ``tufile`` is
always excluded (separate migration project).  Old ``single``-category datasets
(listed in ``SKIP_TYPES``) are explicitly skipped under ``obsolete_single``
because the new config has no single layout and active daily/hist sources
already cover them; no single->daily merge is attempted.  Anything absent from
the new config is reported, never guessed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from darwin_fetcher import config  # noqa: E402
from darwin_fetcher.paths import resolve_paths  # noqa: E402
from darwin_fetcher.request import normalize_params  # noqa: E402
from darwin_fetcher.constants import MANIFEST_SUFFIX, SCHEMA_VERSION  # noqa: E402
from darwin_fetcher.dates import stamp_fields  # noqa: E402
from darwin_fetcher.writer import hash_data_file  # noqa: E402

# Sources that belong to a different migration project and are never touched.
EXCLUDED_SOURCES = frozenset({"tufile"})

# Old "single"-category datasets are one-file-per-symbol daily snapshots.
# The new config has no single layout; equivalent data is available from
# active daily/hist sources (ohlcvault / massive / yfinance / baostock).
# Merging them would be complex and low-value, so skip them explicitly with a
# clear reason instead of letting them surface as `missing_tokens` / `unmapped_type`.
SKIP_TYPES = frozenset({
    ("tickflow", "stock_single_hk"),
    ("tickflow", "stock_single_us"),
    ("tickflow", "stock_single_1m"),
    ("ftshare", "stock_single_us"),
    ("ftshare", "etf_single"),
    ("baostock", "stock_single_5m"),
})

# Known old->new type renames, keyed by source.  Same-name types pass through;
# anything not in the new config is reported under `unmapped_type`.
BUILTIN_TYPE_MAP: Dict[str, Dict[str, str]] = {
    "tushare": {
        "stock_basic_daily": "stock_fundamentals_daily",
        "stock_basic_hist": "stock_fundamentals_hist",
        "gold_sge_daily": "gold_daily",
        "gold_sge_hist": "gold_hist",
        "stock_index": "stock_index_single",
        "stock_sw": "stock_index_basic_daily",
    },
    "ftshare": {
        "stock_flow_daily_eastmoney": "stock_em_flow_daily",
        "stock_dapan_daily_eastmoney": "stock_em_market_flow_daily",
        "stock_board_constituents_eastmoney": "stock_em_board_members_meta",
        "stock_concept_boards_eastmoney": "stock_em_boards_meta",
        "stock_index_hist_global": "stock_index_global_hist",
        "stock_index_single_global": "stock_index_global_single",
        "stock_code_us": "stock_us_code_meta",
        "stock_hist_us": "stock_us_hist",
        "stock_realtime": "stock_snapshot",
    },
    "tickflow": {
        "stock_hist_hk": "stock_hk_hist",
        "stock_hist_us": "stock_us_hist",
        "etf_code": "stock_hist_1m",
    },
    "ohlcvault": {
        "stock_daily_hk": "stock_hk_daily",
        "stock_daily_us": "stock_us_daily",
        "stock_code_hk": "stock_code_hk",
        "stock_code_us": "stock_code_us",
        "stock_calendar": "stock_calendar",
        "stock_calendar_hk": "stock_calendar_hk",
        "stock_calendar_us": "stock_calendar_us",
    },
}

# Prefixes that mark a terminal fetch outcome.  Same set as lib/done.sh.
DONE_PREFIXES = ("done", "empty", "skip")
SCAN_PREVIEW = 10

# Reasons a file cannot be converted.  Aggregated by (reason, source, old_type,
# hint) instead of printing one line per file -- see Report.render().
SKIP_REASON_TEXT = {
    "excluded_source": "source belongs to a separate migration project",
    "obsolete_single": "old single-category data superseded by active daily/hist sources",
    "unmapped_source": "source absent from new config",
    "unmapped_type": "type (after mapping) absent from new config",
    "too_shallow": "old path has fewer than 3 segments",
    "missing_tokens": "required cli tokens missing from path / sidecar",
    "resolve_error": "new path resolution failed",
    "filtered": "excluded by --source / --types filter",
}
SKIP_ORDER = (
    "excluded_source", "obsolete_single", "unmapped_source", "unmapped_type",
    "too_shallow", "missing_tokens", "resolve_error", "filtered",
)
FAIL_REASON_TEXT = {
    "copy_error": "copy or manifest write failed",
    "wrapper_fail": "fetch_wrapper.sh returned an unexpected exit code",
}
FAIL_ORDER = ("copy_error", "wrapper_fail")

_DATE8 = re.compile(r"^\d{8}$")
_DATE_DASH = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RANGE = re.compile(r"^(\d{8})_(\d{8})$")
_YEAR = re.compile(r"^\d{4}$")
_TMP = re.compile(r"\.tmp\.")


@dataclass
class Unit:
    """One old parquet resolved into a new-tier target."""

    old_path: Path
    source: str
    old_type: str
    new_type: str
    new_data: Path
    new_manifest: Path
    done_base: Path
    date_key: str
    filename: str
    cli: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Report:
    """Self-contained counters for one migration run.

    Volume counters are plain ints; anything that prevented a conversion is
    aggregated in ``skips`` / ``fails`` keyed by
    ``(reason, source, old_type, hint)`` so the final summary is a small table
    rather than one line per parquet file.
    """

    scanned: int = 0            # old parquet files discovered
    resolvable: int = 0         # files that mapped to a valid new path (incl. done)
    skipped_done: int = 0       # already had a terminal done record before this run
    planned: int = 0            # units selected for this run (after --limit)
    copied: int = 0             # parquet files actually copied this run
    skipped_exists: int = 0     # raw+manifest already present, copy skipped
    wrapper_ok: int = 0         # wrapper finished the unit (rc 0 / 6)
    clean_consumed: int = 0     # fetch-done events leased by clean_consumer
    clean_acked: int = 0        # clean jobs settled successfully
    clean_failed: int = 0       # clean jobs parked in failed/
    clean_run: bool = False     # whether the clean drain was attempted
    clean_pending: int = 0      # events emitted since the last drain (drives --clean-every)
    # (reason, source, old_type, hint) -> count
    skips: Counter = field(default_factory=Counter)
    fails: Counter = field(default_factory=Counter)
    # per-reason sample paths, only filled when detail_limit > 0
    samples: Dict[Tuple[str, str, str, str], List[str]] = field(default_factory=dict)
    detail_limit: int = 0
    # Guards the clean_* counters: multiple background drain threads fold their
    # results concurrently. exclude from repr/eq so tests comparing reports are
    # unaffected.
    _clean_lock: threading.Lock = field(default_factory=threading.Lock,
                                        repr=False, compare=False)

    @property
    def completed(self) -> int:
        return self.wrapper_ok

    @property
    def pending(self) -> int:
        # Derived live so a Ctrl-C mid-scan still reports the true backlog.
        return max(0, self.resolvable - self.skipped_done)

    def add_skip(self, reason: str, source: str, old_type: str, hint: str = "",
                 sample: str = "") -> None:
        key = (reason, str(source), str(old_type), str(hint))
        self.skips[key] += 1
        if self.detail_limit > 0 and sample:
            bucket = self.samples.setdefault(key, [])
            if len(bucket) < self.detail_limit:
                bucket.append(sample)

    def add_fail(self, reason: str, source: str, old_type: str, hint: str = "") -> None:
        self.fails[(reason, str(source), str(old_type), str(hint))] += 1

    def merge_clean(self, consumed: int, acked: int, failed: int) -> None:
        """Fold one drain's clean counters in, atomically across drain threads."""
        with self._clean_lock:
            self.clean_run = True
            self.clean_consumed += consumed
            self.clean_acked += acked
            self.clean_failed += failed

    def clean_totals(self) -> Tuple[int, int, int]:
        """Snapshot the clean counters under the same lock."""
        with self._clean_lock:
            return self.clean_consumed, self.clean_acked, self.clean_failed

    def has_fails(self) -> bool:
        return bool(self.fails)

    def render(self) -> str:
        lines = [
            "SUMMARY (migrate old data)",
            "-" * 60,
            f"  old parquet files scanned    : {self.scanned}",
            f"  convertible (resolved)       : {self.resolvable}",
            f"  already converted before     : {self.skipped_done}",
            f"  pending before this run      : {self.pending}",
            f"  planned this run             : {self.planned}",
            f"  completed this run           : {self.completed}",
            f"      copied                   : {self.copied}",
            f"      reused raw+manifest      : {self.skipped_exists}",
            f"  not converted                : {sum(self.skips.values())}",
            f"  failed this run              : {sum(self.fails.values())}",
        ]
        if self.clean_run:
            lines.append(
                f"  clean queue drained          : consumed={self.clean_consumed} "
                f"acked={self.clean_acked} failed={self.clean_failed}"
            )
        lines += self._render_counter("NOT CONVERTED (by reason / source / type)",
                                      self.skips, SKIP_ORDER, SKIP_REASON_TEXT, "file(s)")
        lines += self._render_counter("FAILED THIS RUN (by reason / source / type)",
                                      self.fails, FAIL_ORDER, FAIL_REASON_TEXT, "unit(s)")
        if self.detail_limit:
            lines.append(f"(--detail {self.detail_limit}: sample paths shown above)")
        return "\n".join(lines)

    def _render_counter(self, title: str, counter: Counter, order: Tuple[str, ...],
                        texts: Dict[str, str], unit_label: str) -> List[str]:
        if not counter:
            return []
        lines = ["", f"{title}:"]
        for reason in order:
            keys = sorted(
                (k for k in counter if k[0] == reason),
                key=lambda k: (k[1], k[2], k[3]),
            )
            if not keys:
                continue
            total = sum(counter[k] for k in keys)
            lines.append(f"  [{reason}] {texts.get(reason, reason)} -> {total} {unit_label}")
            for key in keys:
                _, source, old_type, hint = key
                label = f"      {source}/{old_type}"
                if hint:
                    label += f"  ({hint})"
                lines.append(f"{label}: {counter[key]}")
                for sample in self.samples.get(key, []):
                    lines.append(f"          e.g. {sample}")
        return lines


# ---------------------------------------------------------------------------
# old path parsing
# ---------------------------------------------------------------------------


def _dash(date8: str) -> str:
    return f"{date8[:4]}-{date8[4:6]}-{date8[6:]}"


def parse_old_relative(rel: Path, source: str, old_type: str) -> Dict[str, Any]:
    """Extract cli values from an old parquet's path relative to its source.

    Old layouts seen in the wild (old root == new raw root)::

        {source}/{type}/{year}/{date_c}.parquet         daily
        {source}/{type}/{start}_{end}/{symbol}.parquet  hist
        {source}/{type}/{date_c}/{symbol}.parquet       single
        {source}/{type}/{date_c}/{type}.parquet         meta

    Only date / range / symbol tokens matter; the year directory is ignored
    because the new engine derives it from the date.  Values are keys of the
    *new* cli contract (date, symbol, start_date, end_date).
    """
    parts = [p for p in rel.parts if p not in (source, old_type)]
    # Drop the file name; tokens in the directories feed the same context.
    parts = parts[:-1]
    out: Dict[str, Any] = {}
    dates: List[str] = []
    symbols: List[str] = []
    for token in parts:
        m = _RANGE.match(token)
        if m:
            out["start_date"] = _dash(m.group(1))
            out["end_date"] = _dash(m.group(2))
            continue
        if _DATE8.match(token):
            dates.append(_dash(token))
            continue
        if _DATE_DASH.match(token):
            dates.append(token)
            continue
        if _YEAR.match(token):
            continue
        symbols.append(token)
        continue
    stem = rel.stem
    if _DATE8.match(stem):
        dates.append(_dash(stem))
    elif _DATE_DASH.match(stem):
        dates.append(stem)
    elif not _YEAR.match(stem) and stem != old_type:
        symbols.append(stem)
    if dates:
        out["date"] = dates[-1]
    if symbols:
        out["symbol"] = symbols[-1]
    return out


def parse_old_meta(meta_path: Path) -> Dict[str, Any]:
    """Read the old sidecar's params (kwargs) as a fallback token source."""
    if not meta_path.is_file():
        return {}
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw = payload.get("params") or {}
    out: Dict[str, Any] = {}
    if isinstance(raw, dict):
        for key in ("trade_date", "date", "start_date", "end_date"):
            value = raw.get(key)
            if value is None:
                continue
            text = str(value).strip()
            if _DATE8.match(text):
                out[key if key != "trade_date" else "date"] = _dash(text)
            elif _DATE_DASH.match(text):
                out[key if key != "trade_date" else "date"] = text
        symbol = raw.get("symbol") or raw.get("ts_code") or raw.get("code")
        if symbol:
            out["symbol"] = str(symbol)
    return out


# ---------------------------------------------------------------------------
# config + path resolution
# ---------------------------------------------------------------------------


def load_config(root: Path, data_dir: Optional[Path] = None) -> None:
    """Point darwin-config at the data dir then load the package config tree.

    ``data_dir`` defaults to ``root/data``; a caller may override it so a test
    can migrate into an isolated tree without touching production data.  The
    same value is passed to wrappers via ``DFX_DATA_DIR`` (see invoke_wrapper).
    """
    os.environ["DFX_DATA_DIR"] = str((data_dir or (root / "data")).resolve())
    config.load_config()


def merge_type_map(path: Optional[Path]) -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {
        src: dict(mapping) for src, mapping in BUILTIN_TYPE_MAP.items()
    }
    if path:
        extra = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(extra, dict):
            raise ValueError("--type-map must be a JSON object")
        for src, mapping in extra.items():
            if not isinstance(mapping, dict):
                raise ValueError(f"--type-map[{src}] must be an object")
            merged.setdefault(str(src), {}).update({k: str(v) for k, v in mapping.items()})
    return merged


def map_type(
    source: str, old_type: str, mapping: Dict[str, Dict[str, str]]
) -> Optional[str]:
    """old_type -> new_type: explicit map first, then same-name passthrough."""
    return mapping.get(source, {}).get(old_type, old_type)


def resolve_unit(
    *,
    root: Path,
    source: str,
    old_type: str,
    new_type: str,
    tokens: Dict[str, Any],
    done_dir_rel: str,
) -> Unit:
    """Resolve new raw/done paths through the engine's single source of truth."""
    type_cfg = config.type_config(source, new_type)
    cli_args = type_cfg.get("cli_args") or []
    cli: Dict[str, Any] = {"source": source, "type": new_type}
    for key in cli_args:
        if key in ("date", "symbol", "start_date", "end_date", "board_code"):
            if key in tokens:
                cli[key] = tokens[key]

    params = normalize_params(
        cli, type_config=type_cfg, source=source, fetch_type=new_type
    )
    data_path, manifest_path = resolve_paths(
        params=params,
        type_config=type_cfg,
        root=root,
        outfile=None,
        manifest=None,
    )
    date_key = data_path.parent.name
    filename = data_path.stem
    done_base = root / done_dir_rel / source / new_type / date_key
    return Unit(
        old_path=Path(),
        source=source,
        old_type=old_type,
        new_type=new_type,
        new_data=data_path,
        new_manifest=manifest_path,
        done_base=done_base,
        date_key=date_key,
        filename=filename,
        cli=cli,
    )


def is_done(unit: Unit) -> bool:
    return any(
        (unit.done_base / f"{prefix}.{unit.filename}.json").exists()
        for prefix in DONE_PREFIXES
    )


def has_valid_manifest(unit: Unit) -> bool:
    path = unit.new_manifest
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload.get("status") in ("success", "empty") and unit.new_data.is_file()


# ---------------------------------------------------------------------------
# manifest (minimal new-contract fields)
# ---------------------------------------------------------------------------


def read_parquet_shape(path: Path) -> Tuple[int, List[str]]:
    import pyarrow.parquet as pq

    meta = pq.read_metadata(path)
    schema = pq.ParquetFile(path).schema_arrow
    return int(meta.num_rows), [str(name) for name in schema.names]


def build_manifest(unit: Unit, rows: int, columns: List[str]) -> Dict[str, Any]:
    """Only the fields the new pipeline reads; no old-only fields carried over.

    Readers: lib/done.sh reads status/rows/error/data_hash from the manifest and
    projects them into the done record; share/clean reads status/rows from the
    done record.  schema_version/run_id/params/timestamps stay because they are
    part of the new manifest contract and cost nothing to fill.
    """
    digest, size = hash_data_file(unit.new_data)
    # Same timestamp contract as a native fetch manifest (shared stamp helper).
    started = datetime.now(timezone.utc)
    stamps = stamp_fields(started, source=unit.source, fetch_type=unit.new_type,
                          finished_utc=started)
    params = {
        key: value
        for key, value in unit.cli.items()
        if key in ("date", "symbol", "start_date", "end_date", "board_code")
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": f"migrate-{unit.date_key}-{unit.filename}",
        "status": "success" if rows > 0 else "empty",
        "exit_code": 0,
        "rows": rows,
        "columns": columns,
        "params": params,
        "data_hash": digest,
        "data_size_bytes": size,
        **stamps,
        "error": "",
    }


def atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.resolve() == src.resolve():
        return
    # Thread id keeps the temp path unique when --jobs runs units in parallel.
    tmp = dst.with_name(f"{dst.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink()


# ---------------------------------------------------------------------------
# child environment + resident worker lifecycle
# ---------------------------------------------------------------------------


def child_env(
    root: Path,
    unit_data_dir: Path,
    queue_dir: Optional[str] = None,
    worker: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Build the env shared by every wrapper / consumer subprocess.

    Centralising this keeps the three knobs consistent across the fetch
    wrapper, the clean consumer and the resident worker: the project venv on
    PATH, the isolated data dir, the optional event queue, and the optional
    resident-worker coordinates.
    """
    env = dict(os.environ)
    env["DFX_DATA_DIR"] = str(unit_data_dir)
    # Restored hist types are `enabled:false` so cron never fetches them. The
    # CLI no longer re-checks `enabled` (batch is the single gate), so migrate
    # can invoke these types directly without any opt-in flag or env var.
    # Prefer the project's own venv so `python -m darwin_fetcher...` resolves
    # the same interpreter/config as this script.
    for bindir in (root / ".venv" / "bin", root / ".venv" / "Scripts"):
        if bindir.is_dir():
            env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
            break
    if queue_dir:
        env["DFX_EVENT_QUEUE_DIR"] = queue_dir
    else:
        env.pop("DFX_EVENT_QUEUE_DIR", None)
    if worker:
        env.update(worker)
    else:
        env.pop("DFX_WORKER_DIR", None)
        env.pop("DFX_WORKER_NAME", None)
    return env


def worker_start(
    root: Path,
    env: Dict[str, str],
    *,
    handler: str = "darwin_fetcher.worker:handle",
    on_exit: str = "darwin_fetcher.worker:shutdown",
    name: str = "migrate",
) -> Optional[Dict[str, str]]:
    """Start one resident worker; return its env coords or None.

    Mirrors ``dfx::worker::start_stage``. The fetch worker uses the fetch
    handler (resolve+fetch); the clean worker uses ``worker_stages:handle``
    (clean) and has no on_exit hook (clean needs no SDK logout). The wrapper
    detects DFX_WORKER_DIR/NAME and sends its op to this warm process instead
    of paying a cold python start. Failure is non-fatal: wrappers fall back.
    """
    import subprocess

    lib = (root / "scripts" / "lib").as_posix()
    name = f"{name}_{os.getpid()}"
    run_dir = env.get("DFX_RUN_DIR") or str(root / "run")
    # start_stage is positional: <name> <dir> <handler> <max_units> <max_age>
    # <on_exit> <fail_codes>. Always pass the on_exit slot (empty for clean,
    # which needs no SDK logout) so fail_codes stays at position 7.
    script = (
        f'. "{lib}/common.sh"; . "{lib}/worker.sh"; '
        f'dfx::worker::start_stage "{name}" "{run_dir}/worker" '
        f'"{handler}" 1000000 86400 "{on_exit}" 1,2,3,4,7,130 '
        '&& printf "DIR=%s\\nNAME=%s\\n" "$DFX_WORKER_DIR" "$DFX_WORKER_NAME"'
    )
    try:
        proc = subprocess.run(
            ["bash", "-c", script], cwd=str(root), env=env,
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    coords: Dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            coords[key] = value
    if coords.get("DIR") and coords.get("NAME"):
        return {"DFX_WORKER_DIR": coords["DIR"], "DFX_WORKER_NAME": coords["NAME"]}
    return None


def worker_stop(root: Path, env: Dict[str, str], worker: Dict[str, str]) -> None:
    """Stop the resident worker started by :func:`worker_start` (best effort)."""
    import subprocess

    lib = (root / "scripts" / "lib").as_posix()
    name = worker["DFX_WORKER_NAME"]
    script = (
        f'. "{lib}/common.sh"; . "{lib}/worker.sh"; '
        f'DFX_WORKER_NAME="{name}" DFX_WORKER_DIR="{worker["DFX_WORKER_DIR"]}" '
        f'dfx::worker::stop_stage'
    )
    try:
        subprocess.run(
            ["bash", "-c", script], cwd=str(root), env=env,
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------------------
# wrapper invocation (the engine finishes the unit)
# ---------------------------------------------------------------------------


def invoke_wrapper(
    root: Path, unit: Unit, queue_dir: Optional[str] = None,
    worker: Optional[Dict[str, str]] = None,
) -> Tuple[int, str]:
    wrapper = root / "scripts" / "fetch_wrapper.sh"
    if not wrapper.is_file():
        return 2, f"wrapper not found: {wrapper}"
    cmd = [
        "bash",
        str(wrapper),
        "--source",
        unit.source,
        "--type",
        unit.new_type,
        "--root",
        str(root),
    ]
    for key, flag in (
        ("date", "--date"),
        ("symbol", "--symbol"),
        ("start_date", "--start-date"),
        ("end_date", "--end-date"),
        ("board_code", "--board-code"),
    ):
        if key in unit.cli:
            cmd += [flag, str(unit.cli[key])]
    env = child_env(root, unit_data_dir, queue_dir=queue_dir, worker=worker)
    import subprocess

    try:
        proc = subprocess.run(
            cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=300
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 2, str(exc)
    last = ""
    for line in reversed(proc.stdout.splitlines()):
        if line.strip():
            last = line.strip()
            break
    detail = f"rc={proc.returncode} {last}"
    if proc.returncode not in (0, 6):
        detail += f" | stderr={proc.stderr.strip()[-300:]}"
    return proc.returncode, detail


def drain_clean_queue(
    root: Path, queue_dir: str,
    worker: Optional[Dict[str, str]] = None,
) -> Tuple[int, int, int, str]:
    """Drain the fetch-done event queue via clean_consumer.sh (D25).

    Same mechanism fetch_batch.sh uses for its inline/final sweeps: the consumer
    leases each event, runs clean_wrapper on the fetch done record, and settles
    the job.  It is drain-once and idempotent (a fresh clean unit is an ack), so
    a leftover from a prior interrupted run is harmless. When ``worker`` is
    given, its coords reach clean_wrapper so its clean op uses the warm stage
    worker instead of a cold ``darwin-clean`` start per job.

    Returns ``(consumed, acked, failed, detail)`` parsed from the consumer's
    final ``CONSUMER drained:`` log line.  A missing consumer script, or a
    consumer-level error, is reported as a synthetic failed drain rather than
    raising -- a clean failure must not abort the migration summary.
    """
    import re
    import subprocess

    consumer = root / "scripts" / "utils" / "clean_consumer.sh"
    if not consumer.is_file():
        return 0, 0, 0, f"consumer not found: {consumer}"
    cmd = [
        "bash", str(consumer),
        "--queue", queue_dir,
        "--root", str(root),
    ]
    # The consumer forks clean_wrapper.sh per job; give it the same venv/data
    # environment plus the clean worker coords, so each clean op hits the warm
    # stage worker. No event queue on the consumer (it drains the one we pass).
    env = child_env(root, unit_data_dir, worker=worker)
    try:
        proc = subprocess.run(
            cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=1800
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 0, 0, 0, f"consumer error: {exc}"
    text = proc.stdout + "\n" + proc.stderr
    match = re.search(
        r"CONSUMER drained:\s*consumed=(\d+)\s+acked=(\d+)\s+failed=(\d+)", text
    )
    if match:
        consumed, acked, failed = (int(match.group(i)) for i in (1, 2, 3))
        return consumed, acked, failed, f"rc={proc.returncode}"
    tail = text.strip().splitlines()
    return 0, 0, 0, f"rc={proc.returncode} no drain line; tail={tail[-1][:120] if tail else ''}"


def drain_and_record(
    root: Path, queue_dir: str, report: Report,
    worker: Optional[Dict[str, str]] = None,
) -> Tuple[int, int, int]:
    """Drain once and fold the result into the report (cumulative counters).

    Used by every background drain thread and the final sweep, so the summary
    always reports the total across all drains in the run. Counter folding is
    lock-protected because several drain threads call this concurrently.
    """
    consumed, acked, failed, detail = drain_clean_queue(root, queue_dir, worker=worker)
    report.merge_clean(consumed, acked, failed)
    # Nothing about a successful drain is new information: the run total is in
    # the final summary, and 4 consumer threads otherwise print one line per
    # drain (~40 lines/100 units). Only surface drains that parked a failed job
    # so a real problem stays visible.
    if failed:
        print(f"CLEAN QUEUE drain FAILED: {detail} consumed={consumed} "
              f"acked={acked} failed={failed}", file=sys.stderr)
    return consumed, acked, failed


class BackgroundCleaner:
    """Run N clean consumers in parallel while units are migrated.

    A single consumer was the bottleneck: fetch produced events at jobs×worker
    speed while clean settled them one at a time with a cold python start per
    job, so the queue grew unboundedly. Now ``jobs`` daemon threads each run the
    same ``drain_clean_queue`` used by fetch_batch.sh; each consumer process
    leases jobs atomically (``mv``), so threads never claim the same job. The
    clean worker (if started) makes each clean op a warm request. ``stop()``
    joins every thread and does a final sweep so no event is left for cron.
    """

    def __init__(self, root: Path, queue_dir: str, report: Report,
                 poll: float = 0.5, jobs: int = 4,
                 worker: Optional[Dict[str, str]] = None):
        self.root = root
        self.queue_dir = queue_dir
        self.report = report
        self.poll = poll
        self.worker = worker
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._run, daemon=True,
                             name=f"migrate-clean-drainer-{i + 1}")
            for i in range(max(1, jobs))
        ]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                drain_and_record(self.root, self.queue_dir, self.report,
                                 worker=self.worker)
            except Exception as exc:  # noqa: BLE001 - a drain error must not kill the thread
                print(f"CLEAN QUEUE background drain error: {exc}", file=sys.stderr)
            self._stop.wait(self.poll)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=60)
        # Final sweep: catch events emitted between the last drain and stop.
        drain_and_record(self.root, self.queue_dir, self.report, worker=self.worker)


# ---------------------------------------------------------------------------
# scan / apply
# ---------------------------------------------------------------------------


def iter_old_parquets(old_root: Path) -> Iterable[Path]:
    for path in sorted(old_root.rglob("*.parquet")):
        if _TMP.search(path.name):
            continue
        yield path


def build_units(
    *,
    old_root: Path,
    root: Path,
    sources: Optional[List[str]],
    types: Optional[List[str]],
    mapping: Dict[str, Dict[str, str]],
    done_dir_rel: str,
    report: Report,
) -> List[Unit]:
    """Scan, map and resolve every old parquet; classify into units or skips."""
    known_sources = set(config.sources())
    known_types: Dict[str, set] = {
        src: set(config.list_types(src)) for src in known_sources
    }
    units: List[Unit] = []
    for old_path in iter_old_parquets(old_root):
        report.scanned += 1
        rel = old_path.relative_to(old_root)
        parts = rel.parts
        if len(parts) < 3:
            # No reliable source/type can be recovered; group all such files
            # together and use the relative path as a hint.
            report.add_skip("too_shallow", "-", "-", str(rel), sample=str(rel))
            continue
        source, old_type = parts[0], parts[1]
        if source in EXCLUDED_SOURCES:
            report.add_skip("excluded_source", source, old_type, sample=str(rel))
            continue
        if sources and source not in sources:
            report.add_skip("filtered", source, old_type, sample=str(rel))
            continue
        if source not in known_sources:
            report.add_skip("unmapped_source", source, old_type, sample=str(rel))
            continue
        if (source, old_type) in SKIP_TYPES:
            report.add_skip("obsolete_single", source, old_type, sample=str(rel))
            continue
        new_type = map_type(source, old_type, mapping)
        if not new_type or new_type not in known_types.get(source, set()):
            report.add_skip("unmapped_type", source, old_type, f"-> {new_type or '-'}",
                            sample=str(rel))
            continue
        if types and new_type not in types and old_type not in types:
            report.add_skip("filtered", source, old_type, sample=str(rel))
            continue

        tokens = parse_old_relative(rel, source, old_type)
        for key, value in parse_old_meta(old_path.with_name(old_path.stem + MANIFEST_SUFFIX)).items():
            tokens.setdefault(key, value)

        # Guard against normalize_params silently defaulting a missing date to
        # "today", which would migrate an old file under the wrong date_key.
        type_cfg = config.type_config(source, new_type)
        needed = [
            key
            for key in (type_cfg.get("cli_args") or [])
            if key in ("date", "symbol", "start_date", "end_date", "board_code")
        ]
        missing = [key for key in needed if key not in tokens]
        if missing:
            report.add_skip("missing_tokens", source, old_type, ",".join(missing),
                            sample=str(rel))
            continue

        try:
            unit = resolve_unit(
                root=root,
                source=source,
                old_type=old_type,
                new_type=new_type,
                tokens=tokens,
                done_dir_rel=done_dir_rel,
            )
        except Exception as exc:  # config/template errors must not abort a scan
            report.add_skip("resolve_error", source, old_type, type(exc).__name__,
                            sample=str(rel))
            continue
        unit.old_path = old_path
        report.resolvable += 1
        if is_done(unit):
            report.skipped_done += 1
            continue
        units.append(unit)
    return units


def preview(
    units: List[Unit],
    *,
    scan: bool,
    show_preview: bool,
    limit: Optional[int],
    root: Path,
) -> List[Unit]:
    """Optionally print the first 10 conversions; scan mode returns no units.

    The 10-line detail is opt-in via ``--preview`` so a plain scan/apply run stays
    quiet until the final summary. ``scan`` only controls whether units are
    returned for execution (no writes); the two flags are independent.
    """
    if show_preview:
        print(f"PREVIEW (first {min(SCAN_PREVIEW, len(units))} of {len(units)} conversions)")
        for i, unit in enumerate(units[:SCAN_PREVIEW], 1):
            try:
                data_rel = unit.new_data.relative_to(root)
            except ValueError:
                data_rel = unit.new_data
            print(f"  [{i:>2}] {unit.old_path.name}")
            print(f"       source/type : {unit.source}/{unit.old_type} -> {unit.new_type}")
            print(f"       cli         : {unit.cli}")
            print(f"       raw         : {data_rel}")
            print(f"       done        : {unit.done_base}/{DONE_PREFIXES[0]}.{unit.filename}.json")
    if scan:
        if not show_preview:
            print("(scan mode: no files written)")
        return []
    todo = list(units)
    if limit is not None:
        todo = todo[:limit]
    return todo


def _apply_one(unit: Unit, queue_dir: Optional[str],
               worker: Optional[Dict[str, str]]) -> Tuple[str, str, str, str, str]:
    """Do one unit's copy + wrapper off the report's thread.

    Returns ``(kind, copy_note, wrapper_detail, fail_reason, fail_hint)`` where
    ``kind`` is one of ``done`` / ``exists`` / ``copied`` / ``copy_error`` /
    ``wrapper_fail``. ``copy_note`` is e.g. ``rows=N``; ``wrapper_detail`` is
    the wrapper's result line. No shared state is touched here, so this is safe
    to run in a thread pool; the caller folds results into the report in order.
    """
    if is_done(unit):
        return "done", "", "", "", ""
    copy_note = ""
    if has_valid_manifest(unit):
        kind = "exists"
    else:
        try:
            rows, columns = read_parquet_shape(unit.old_path)
            atomic_copy(unit.old_path, unit.new_data)
            atomic_write_json(unit.new_manifest, build_manifest(unit, rows, columns))
            kind, copy_note = "copied", f"rows={rows}"
        except Exception as exc:  # noqa: BLE001 - report a failure, keep going
            return "copy_error", "", str(exc), "copy_error", type(exc).__name__
    rc, wrapper_detail = invoke_wrapper(unit_root, unit, queue_dir=queue_dir, worker=worker)
    if rc in (0, 6):
        return kind, copy_note, wrapper_detail, "", ""
    return "wrapper_fail", copy_note, wrapper_detail, "wrapper_fail", f"rc={rc}"


def _fold_unit_result(unit: Unit, result: Tuple[str, str, str, str, str],
                      report: Report) -> bool:
    """Fold one ``_apply_one`` result into the report; return wrapper_ok."""
    kind, copy_note, wrapper_detail, fail_reason, fail_hint = result
    if kind == "done":
        report.skipped_done += 1
        print("  SKIP done record exists")
    elif kind == "exists":
        report.skipped_exists += 1
        print("  SKIP raw parquet + valid manifest already present")
    elif kind == "copied":
        report.copied += 1
        print(f"  COPY {copy_note} -> {unit.new_data}")
    elif kind == "copy_error":
        report.add_fail(fail_reason, unit.source, unit.new_type, fail_hint)
        print(f"  ERROR {wrapper_detail}")
        return False
    # copied / exists both reached the wrapper
    print(f"  WRAPPER {wrapper_detail}")
    if kind == "wrapper_fail":
        report.add_fail(fail_reason, unit.source, unit.new_type, fail_hint)
        return False
    report.wrapper_ok += 1
    return True


def _ordered_results(units: List[Unit], jobs: int, queue_dir: Optional[str],
                     worker: Optional[Dict[str, str]]):
    """Yield ``(unit, result)`` in submission order, running up to ``jobs``
    units concurrently. A generator keeps the pool alive across yields, so
    output stays progressive while results fold deterministically in order.
    """
    if jobs <= 1:
        for unit in units:
            yield unit, _apply_one(unit, queue_dir, worker)
        return
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(_apply_one, u, queue_dir, worker) for u in units]
        for unit, future in zip(units, futures):
            yield unit, future.result()


def apply_units(
    units: List[Unit], report: Report, queue_dir: Optional[str] = None,
    clean_every: int = 0, jobs: int = 1,
    worker: Optional[Dict[str, str]] = None,
) -> None:
    """Copy+backfill each unit; drain the clean queue every ``clean_every`` units.

    ``jobs>1`` runs the per-unit copy+wrapper in a thread pool (the work is
    I/O/subprocess bound, so threads suffice). Only the main thread mutates the
    report, so counters stay race-free. Results are folded in submission order
    for readable output and deterministic drain cadence. A final sweep in main
    still catches the tail; ``clean_every=0`` disables inline drains.
    """
    since_drain = 0
    for i, (unit, result) in enumerate(_ordered_results(units, jobs, queue_dir, worker), 1):
        print(f"[{i}/{len(units)}] {unit.source}/{unit.new_type}@{unit.date_key}/{unit.filename}")
        ok = _fold_unit_result(unit, result, report)
        if ok and queue_dir:
            since_drain += 1
            if clean_every and since_drain >= clean_every:
                drain_and_record(unit_root, queue_dir, report)
                since_drain = 0


# module-level context set in main; keeps the per-unit signatures simple.
unit_root: Path = Path.cwd()
unit_data_dir: Path = unit_root / "data"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def default_root() -> Path:
    """Production root when present, else cwd.

    The script normally runs inside the container at ``/opt/darwin``; defaulting
    there means an operator typing only the subcommand gets the right tree.
    Local dev/checkout runs fall back to the current directory.
    """
    prod = Path("/opt/darwin")
    return prod if prod.is_dir() else Path.cwd()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Migrate old-layout parquet into the new darwin-fetcher tree.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--old-root", type=Path, default=None,
        help="Old data root (default: <root>/data/old, e.g. /opt/darwin/data/old)",
    )
    parser.add_argument(
        "--root", type=Path, default=None,
        help="New project root (default: /opt/darwin if present, else cwd)"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=None,
        help="Override the new data dir (default: <root>/data); useful for isolated tests",
    )
    parser.add_argument(
        "--source", action="append", default=[], help="Limit sources (repeatable/comma-separated)"
    )
    parser.add_argument(
        "--types", default="", help="Limit new types (comma-separated) - generally unnecessary"
    )
    parser.add_argument("--type-map", type=Path, help="JSON overrides for old->new type mapping")
    parser.add_argument(
        "--detail", type=int, metavar="N", default=0,
        help="Show up to N sample source paths per skip reason in the final summary",
    )
    parser.add_argument(
        "--scan", action="store_true", help="Scan only, no writes (add --preview for details)"
    )
    parser.add_argument(
        "--preview", action="store_true",
        help="Print details of the first 10 conversions (combine with --scan/--apply)"
    )
    parser.add_argument(
        "--apply", action="store_true", help="Actually copy + invoke wrapper (default: dry-run)"
    )
    parser.add_argument(
        "--limit", type=int, default=None, help="Cap units processed (small-batch validation)"
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="Re-copy even when target is already done"
    )
    parser.add_argument(
        "--no-clean", action="store_true",
        help="Do not drive the clean queue (no fetch-done event, no inline drain); "
             "leave cleaning to clean_batch.sh / cron",
    )
    parser.add_argument(
        "--clean-every", type=int, metavar="N", default=10,
        help="Fallback only (with --no-background-clean): drain after every N "
             "migrated units; 0 keeps only the final sweep",
    )
    parser.add_argument(
        "--no-background-clean", action="store_true",
        help="Disable the continuous background clean consumer; fall back to "
             "inline --clean-every drains + final sweep",
    )
    parser.add_argument(
        "--clean-poll", type=float, metavar="SEC", default=0.5,
        help="Background cleaner idle poll interval in seconds (default: 0.5)",
    )
    parser.add_argument(
        "--jobs", type=int, metavar="N", default=2,
        help="Copy/fetch side concurrency: run up to N units concurrently "
             "(default: 2). The resident worker is serial, so jobs parallelises "
             "the copy + wrapper shell work it cannot cover; 1 for serial",
    )
    parser.add_argument(
        "--clean-jobs", type=int, metavar="N", default=4,
        help="Clean side concurrency: number of parallel clean consumers "
             "(default: 4). Higher than --jobs on purpose so cleaning drains "
             "faster than copying produces events; 1 for a single consumer",
    )
    parser.add_argument(
        "--no-worker", action="store_true",
        help="Do not start the resident fetch worker; each unit pays a cold "
             "darwin-fetch start (still correct, just slower)",
    )
    parser.add_argument(
        "--no-clean-worker", action="store_true",
        help="Do not start the resident clean worker; each clean job pays a "
             "cold darwin-clean start (still correct, just slower)",
    )
    args = parser.parse_args(argv)
    if args.scan and args.apply:
        parser.error("--scan and --apply are mutually exclusive")
    if args.detail < 0:
        parser.error("--detail must be >= 0")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be >= 1")
    if args.clean_every < 0:
        parser.error("--clean-every must be >= 0")
    if args.jobs < 1:
        parser.error("--jobs must be >= 1")
    if args.clean_jobs < 1:
        parser.error("--clean-jobs must be >= 1")
    if args.clean_poll <= 0:
        parser.error("--clean-poll must be > 0")
    return args


def split_csv(values: Any, extra: str = "") -> List[str]:
    if isinstance(values, str):
        parts = [values]
    else:
        parts = list(values)
    if extra:
        parts.append(extra)
    joined = ",".join(parts)
    return [item for item in joined.replace(" ", ",").split(",") if item]


def main(argv: Optional[List[str]] = None) -> int:
    global unit_root, unit_data_dir
    args = parse_args(argv)
    unit_root = (args.root or default_root()).resolve()
    unit_data_dir = (args.data_dir or (unit_root / "data")).resolve()

    report = Report(detail_limit=args.detail)
    interrupted = False
    status = 0
    # D25: mirror fetch_batch.sh -- when applying with clean enabled, export a
    # fetch-done queue to each wrapper and drain it after the units land.
    # Explicit DFX_EVENT_QUEUE_DIR wins; otherwise use the configured queue
    # (honors DFX_RUN_DIR), resolved against root. --no-clean / dry-run / scan
    # leave it unset so no event is emitted and no drain runs.
    queue_dir: Optional[str] = None
    worker: Optional[Dict[str, str]] = None
    clean_worker: Optional[Dict[str, str]] = None
    cleaner: Optional[BackgroundCleaner] = None
    try:
        old_root = (args.old_root or (unit_root / "data" / "old")).resolve()
        if not old_root.is_dir():
            print(f"ERROR old root not found: {old_root}", file=sys.stderr)
            status = 2
            return status

        load_config(unit_root, unit_data_dir)
        done_dir_rel = str(config.setting("fetcher.storage.done_dir") or "data/done/fetch")
        if args.apply and not args.no_clean:
            queue_dir = os.environ.get("DFX_EVENT_QUEUE_DIR")
            if not queue_dir:
                configured = config.setting("storage.queue") or "run/queue/fetch-done"
                qpath = Path(str(configured))
                queue_dir = str(qpath if qpath.is_absolute() else unit_root / qpath)
        mapping = merge_type_map(args.type_map)
        sources = split_csv(args.source) or None
        types = split_csv([args.types]) or None

        units = build_units(
            old_root=old_root,
            root=unit_root,
            sources=sources,
            types=types,
            mapping=mapping,
            done_dir_rel=done_dir_rel,
            report=report,
        )

        if args.scan:
            preview(units, scan=True, show_preview=args.preview, limit=None, root=unit_root)
        else:
            todo = preview(
                units, scan=False, show_preview=args.preview,
                limit=args.limit, root=unit_root,
            )
            report.planned = len(todo)
            print(f"PLAN {len(todo)} unit(s) (apply={args.apply}, limit={args.limit})")
            if args.apply:
                # Resident fetch worker (default on): one warm python for every
                # wrapper's resolve+fetch instead of a cold start per unit.
                if not args.no_worker:
                    worker = worker_start(unit_root, child_env(unit_root, unit_data_dir))
                    print(f"WORKER fetch {'ready' if worker else 'unavailable (one-shot fallback)'}")
                # Resident clean worker (default on): the clean stage worker
                # (worker_stages:handle) removes the ~1.6s cold darwin-clean
                # start per event. Without it the consumer cannot keep up with
                # jobs-wide fetch production and the queue grows unbounded.
                if queue_dir and not args.no_clean_worker:
                    clean_worker = worker_start(
                        unit_root, child_env(unit_root, unit_data_dir),
                        handler="darwin_fetcher.worker_stages:handle",
                        on_exit="", name="migrate_clean",
                    )
                    print(f"WORKER clean {'ready' if clean_worker else 'unavailable (one-shot fallback)'}")
                # Continuous parallel cleaner (default on): jobs consumer threads
                # settle events while copy continues, no per-N stall or backlog.
                if queue_dir and not args.no_background_clean:
                    cleaner = BackgroundCleaner(unit_root, queue_dir, report,
                                                poll=args.clean_poll, jobs=args.clean_jobs,
                                                worker=clean_worker)
                    cleaner.start()
                    clean_every = 0  # inline drains would double-drain
                else:
                    clean_every = args.clean_every
                apply_units(todo, report, queue_dir=queue_dir,
                            clean_every=clean_every, jobs=args.jobs, worker=worker)
                # Final convergence: background cleaner sweeps on stop; inline
                # mode sweeps here (like fetch_batch.sh). Both are idempotent.
                if cleaner is not None:
                    cleaner.stop()
                    cleaner = None
                elif queue_dir and report.wrapper_ok:
                    drain_and_record(unit_root, queue_dir, report, worker=clean_worker)
                status = 1 if report.has_fails() else 0
            else:
                print("(dry-run: pass --apply to copy and invoke wrappers)")
    except KeyboardInterrupt:
        interrupted = True
        status = 130
        print(
            "\nINTERRUPTED by user (Ctrl-C); summary below reflects work done so far.",
            file=sys.stderr,
        )
        if cleaner is not None:
            cleaner.stop()  # joins + final sweep of the emitted tail
            cleaner = None
        elif queue_dir and report.wrapper_ok:
            drain_and_record(unit_root, queue_dir, report, worker=clean_worker)
    finally:
        if worker is not None:
            worker_stop(unit_root, child_env(unit_root, unit_data_dir), worker)
        if clean_worker is not None:
            worker_stop(unit_root, child_env(unit_root, unit_data_dir), clean_worker)
        # Always print the final statistics -- normal finish, dry-run, scan,
        # Ctrl-C or an unexpected exception during apply.
        print("-" * 60)
        print("FINAL" + (" (INTERRUPTED)" if interrupted else ""))
        print(report.render())
    return status


if __name__ == "__main__":
    sys.exit(main())
