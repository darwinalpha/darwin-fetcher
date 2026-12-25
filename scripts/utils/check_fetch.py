#!/usr/bin/env python
# scripts/utils/check_fetch.py
"""Read-only consistency + universe coverage report for the fetch layer.

Why not port the 1571-line shell script:
  * most of it re-implements a jq index/mtime join that Python does in one pass;
  * its --fix_* flags mutate done/raw directly, bypassing the wrapper -- a
    second writer of checkpoints. In this architecture the only repair path is
    "re-run fetch_batch": prefilter reads the records and re-issues the units.

What is checked (per source/type, optionally filtered by mtime window):
  done.* / empty.* / fail.* / skip.* / processed records
  done record whose data_path is missing  -> done_no_raw
  raw parquet with no done record         -> raw_no_done
  rows == 0                               -> suspicious_empty (counted in SUMMARY)
  retries from manifest params.attempts   -> attempts histogram
  current universe coverage               -> universe_expected / universe_missing
      Replaces the old static .expect count: for each loop-complete group, the
      expected symbols are resolved live from the configured loop handler and
      filtered by darwin-symbols list_date / delist_date against the group's
      date_key range. Symbols with no checkpoint at all are missing from the
      old data and need a fresh download (not a backfill or fail replay).

Speed: the done and raw trees are each walked once, indexed by data_path, then
joined in memory. --jobs parallelises the per-file stat/json reads (the dominant
cost on a network drive). This replaces the old O(raw x done) nested scan.

Repair payload: --json includes a "repair" object with fully enumerated
  backfill:        raw exists, done record missing -> write done from the manifest
  retry_fail:      fail.* record within the cumulative attempt budget -> replay via
                   fetch_wrapper --run + resident worker (exhausted units stay
                   in the report but are not replayed; --overwrite forces)
  missing_symbols: symbol in current universe with no checkpoint -> fresh fetch
The text report only prints counts; --max-examples caps the example labels.

Usage:
    .venv/Scripts/python.exe scripts/utils/check_fetch.py --root DIR
    .venv/Scripts/python.exe scripts/utils/check_fetch.py --source baostock --type stock_hist --json
    ./scripts/utils/check_fetch.py --root /opt/darwin --jobs 8 --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

PREFIXES = ("done.", "empty.", "fail.", "skip.", "processed.")
# Mirror DFX_DONE_MAX_ATTEMPTS in scripts/lib/done.sh (shared fail/empty budget).
MAX_ATTEMPTS = int(os.environ.get("DFX_DONE_MAX_ATTEMPTS", "3"))
_RANGE_KEY = re.compile(r"^(\d{8})_(\d{8})$")
_DAY_KEY = re.compile(r"^(\d{8})$")


def region_for_type(ftype: str) -> str:
    """Mirror dfx::batch::region_for_type_into (shell tier)."""
    if "_global_" in ftype:
        return "global"
    if ftype.startswith(("stock_us_", "etf_us_")):
        return "us"
    if ftype.startswith(("stock_hk_", "etf_hk_")):
        return "hk"
    return "cn"


def date_bounds(date_key: str) -> tuple[str, str] | None:
    """Parse a group directory name into (start, end) YYYYMMDD bounds."""
    m = _RANGE_KEY.fullmatch(date_key)
    if m:
        return m.group(1), m.group(2)
    m = _DAY_KEY.fullmatch(date_key)
    if m:
        return m.group(1), m.group(1)
    return None


def date_args_for(start: str, end: str) -> str:
    """Shell word list reproducing the batch tier's date dimension."""
    return f"--date {start}" if start == end else f"--start-date {start} --end-date {end}"


def _yyyymmdd(value: Any) -> str:
    """Normalise a darwin-symbols date (Timestamp / str / NA) to YYYYMMDD."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text or text.lower() in ("nan", "nat", "<na>", "none", "null"):
        return ""
    text = text.replace("-", "").replace("/", "")[:8]
    return text if len(text) == 8 and text.isdigit() else ""


def _loop_ref(source: str, ftype: str) -> str | None:
    """Return the configured loop ref, or None for types with no symbol dimension."""
    from darwin_fetcher import config

    cfg = config.type_config(source, ftype)
    loop = cfg.get("loop")
    item_arg = cfg.get("item_arg")
    loop_s = "" if loop is None else str(loop).strip()
    item_s = "" if item_arg is None else str(item_arg).strip()
    if not loop_s and not item_s:
        return None
    return loop_s  # "" means the default auto loop


def _universe_frame(loop_ref: str, region: str) -> tuple[list[str], list[str], list[str]]:
    """Dispatch the current loop handler and keep symbol + listing dates."""
    import contextlib
    import io

    from darwin_handler import dispatch
    from darwin_fetcher.loops import DEFAULT_LOOP, LOOP_REGISTRY, AutoSymbols

    params = {"auto": AutoSymbols(region)}
    ctx = {"stage": "fetch", "hook": "fetch.loop", "region": region}
    with contextlib.redirect_stdout(io.StringIO()):
        items = dispatch(loop_ref or DEFAULT_LOOP, params, ctx, registry=LOOP_REGISTRY)
    if hasattr(items, "columns") and "symbol" in items.columns:
        symbols = [str(s) for s in items["symbol"]]
        n = len(symbols)
        ld = ([_yyyymmdd(v) for v in items["list_date"]]
              if "list_date" in items.columns else [""] * n)
        dd = ([_yyyymmdd(v) for v in items["delist_date"]]
              if "delist_date" in items.columns else [""] * n)
        return symbols, ld, dd
    symbols = [str(s) for s in items]
    return symbols, [""] * len(symbols), [""] * len(symbols)


def _expected_symbols(
    universe: tuple[list[str], list[str], list[str]], start: str, end: str
) -> list[str]:
    """Universe symbols that existed during the group's [start, end] range."""
    symbols, list_dates, delist_dates = universe
    return [
        sym for sym, ld, dd in zip(symbols, list_dates, delist_dates)
        if (not (list_day := _yyyymmdd(ld)) or list_day <= end)
        and (not (delist_day := _yyyymmdd(dd)) or delist_day >= start)
    ]


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def _in_window(mtime: float, since: float, until: float) -> bool:
    return (since <= 0 or mtime >= since) and (until <= 0 or mtime <= until)


def _date_arg(value: str) -> float:
    if not value:
        return 0.0
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return time.mktime(time.strptime(value, fmt))
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(f"bad date: {value} (use YYYY-MM-DD)")


def _parallel(fn: Any, items: list[Any], jobs: int) -> list[Any]:
    if jobs <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return [row for row in pool.map(fn, items) if row is not None]


def check(
    root: Path,
    source: str,
    ftype: str,
    since: float,
    until: float,
    jobs: int = 1,
    include_payload: bool = False,
) -> list[dict[str, Any]]:
    done_root = root / "data" / "done" / "fetch"
    raw_root = root / "data" / "raw"

    # ---- 1. walk both trees once; filter by source/type as early as possible ----
    done_items: list[tuple[Path, str, str, tuple[str, ...]]] = []
    if done_root.is_dir():
        for path in done_root.rglob("*.json"):
            if path.name.startswith("_complete.") or ".tmp." in path.name:
                continue
            parts = path.relative_to(done_root).parts
            if len(parts) < 3:
                continue
            src, typ = parts[0], parts[1]
            if source and src != source:
                continue
            if ftype and typ != ftype:
                continue
            done_items.append((path, src, typ, parts))

    raw_items: list[tuple[str, str, str, Path, tuple[str, ...]]] = []
    if raw_root.is_dir():
        for path in raw_root.rglob("*.parquet"):
            parts = path.relative_to(raw_root).parts
            if len(parts) < 3:
                continue
            src, typ = parts[0], parts[1]
            if source and src != source:
                continue
            if ftype and typ != ftype:
                continue
            raw_items.append((path.relative_to(root).as_posix(), src, typ, path, parts))

    # ---- 2. parallel stat + json; one manifest read per done record ----
    def read_done(item: tuple[Path, str, str, tuple[str, ...]]) -> dict[str, Any] | None:
        path, src, typ, parts = item
        prefix = next((p for p in PREFIXES if path.name.startswith(p)), None)
        if prefix is None:
            return None
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        record = _load_json(path)
        manifest_rel = str(record.get("manifest_path") or "")
        meta: dict[str, Any] = {}
        if manifest_rel:
            candidate = Path(manifest_rel)
            meta = _load_json(candidate if candidate.is_absolute() else root / candidate)
        attempts = 1
        params = meta.get("params")
        if isinstance(params, dict):
            try:
                attempts = int(params.get("attempts") or 1)
            except (TypeError, ValueError):
                attempts = 1
        # Shell-owned checkpoint attempts (distinct from SDK params.attempts):
        # shared fail/empty retry budget for the current UTC day.
        try:
            done_attempts = int(record.get("attempts") or 1)
        except (TypeError, ValueError):
            done_attempts = 1
        finished_day = str(
            record.get("finished_at_utc") or record.get("finished_at") or ""
        )[:10]
        return {
            "path": path,
            "source": src,
            "type": typ,
            "parts": parts,
            "date_key": parts[2] if len(parts) > 2 else "",
            "filename": path.name[len(prefix):-5],
            "label": "/".join(parts[2:]),
            "mtime": mtime,
            "prefix": prefix,
            "data_rel": str(record.get("data_path") or ""),
            "manifest_rel": manifest_rel,
            "status": str(meta.get("status") or ""),
            "rows": int(meta.get("rows") or 0),
            "attempts": attempts,
            "done_attempts": done_attempts,
            "finished_day": finished_day,
            "cmd": record.get("cmd") or [],
            "error": str(record.get("error") or ""),
            "done_path": path.relative_to(root).as_posix(),
        }

    def read_raw(item: tuple[str, str, str, Path, tuple[str, ...]]) -> dict[str, Any] | None:
        rel, src, typ, path, parts = item
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        return {
            "rel": rel,
            "source": src,
            "type": typ,
            "path": path,
            "parts": parts,
            "date_key": parts[2] if len(parts) > 2 else "",
            "filename": path.stem,
            "mtime": mtime,
        }

    done_rows = _parallel(read_done, done_items, jobs)
    raw_rows = _parallel(read_raw, raw_items, jobs)

    buckets: dict[tuple[str, str], Counter] = defaultdict(Counter)
    details: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    attempts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    backfill: list[dict[str, Any]] = []
    retry_fail: list[dict[str, Any]] = []

    # ---- 3. index done records by data_path (all records; window applied later) ----
    done_by_data: dict[str, dict[str, Any]] = {}
    for row in done_rows:
        key = (row["source"], row["type"])
        if not _in_window(row["mtime"], since, until):
            continue
        buckets[key][row["prefix"]] += 1
        attempts[key][row["attempts"]] += 1
        data_rel = row["data_rel"]

        if row["prefix"] == "done.":
            if data_rel and not (root / data_rel).is_file():
                buckets[key]["done_no_raw"] += 1
                details[key]["done_no_raw"].append(row["label"])
            if data_rel and data_rel not in done_by_data:
                done_by_data[data_rel] = row
        elif row["prefix"] == "empty." and data_rel and (root / data_rel).is_file():
            buckets[key]["empty_with_raw"] += 1
            details[key]["empty_with_raw"].append(row["label"])
        elif row["prefix"] == "fail.":
            # Full-chain retry budget: once the cumulative shared fail/empty
            # budget is exhausted, repair_fetch must not replay the unit
            # either, matching dfx::done::is_processed.
            if row["done_attempts"] >= MAX_ATTEMPTS:
                continue
            retry_fail.append({
                "source": row["source"],
                "type": row["type"],
                "date_key": row["date_key"],
                "filename": row["filename"],
                "done_path": row["done_path"],
                "error": row["error"],
                "cmd": row["cmd"],
            })
        if row["rows"] == 0:
            buckets[key]["suspicious_empty"] += 1
            details[key]["suspicious_empty"].append(row["label"])

    # ---- 4. raw without any done record -> repair.backfill ----
    def meta_for_raw(rel: str) -> dict[str, Any]:
        meta_path = root / f"{rel}.meta.json"
        meta = _load_json(meta_path)
        return {
            "manifest_path": f"{rel}.meta.json",
            "status": str(meta.get("status") or ""),
            "rows": int(meta.get("rows") or 0),
        }

    raw_missing = [row for row in raw_rows if row["rel"] not in done_by_data]
    raw_meta = _parallel(lambda row: meta_for_raw(row["rel"]), raw_missing, jobs)
    for row, meta in zip(raw_missing, raw_meta):
        key = (row["source"], row["type"])
        if not _in_window(row["mtime"], since, until):
            continue
        buckets[key]["raw_no_done"] += 1
        details[key]["raw_no_done"].append(row["rel"])
        backfill.append({
            "source": row["source"],
            "type": row["type"],
            "date_key": row["date_key"],
            "filename": row["filename"],
            "data_path": row["rel"],
            **meta,
        })

    # ---- 5. current universe coverage -> repair.missing_symbols ----
    # A _complete.json group has walked its loop to the end; its expected
    # symbols come from the LIVE configured loop (replacing the old static
    # .expect count), filtered by darwin-symbols list_date/delist_date against
    # the group's date_key range. New listings are never demanded for ranges
    # before their list_date, and delisted names are never demanded after
    # delisting. Symbols with no checkpoint at all need a fresh fetch.
    universe_counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    universe_cache: dict[tuple[str, str], tuple[list[str], list[str], list[str]]] = {}
    missing_symbols: list[dict[str, Any]] = []
    if done_root.is_dir():
        markers = []
        for marker in sorted(done_root.glob("*/*/*/_complete.json")):
            try:
                mtime = marker.stat().st_mtime
            except OSError:
                continue
            markers.append((marker, mtime))
        # Only load config when there is actually a complete group to evaluate.
        if markers:
            from darwin_fetcher import config

            config.load_config()
        for marker, mtime in markers:
            parts = marker.relative_to(done_root).parts
            if len(parts) != 4:
                continue
            src, typ, date_key, _ = parts
            if source and src != source:
                continue
            if ftype and typ != ftype:
                continue
            if not _in_window(mtime, since, until):
                continue
            bounds = date_bounds(date_key)
            if bounds is None:
                continue
            loop_ref = _loop_ref(src, typ)
            if loop_ref is None:
                continue
            key = (src, typ)
            buckets[key]  # create the row even for a marker-only group
            region = region_for_type(typ)
            cache_key = (loop_ref, region)
            if cache_key not in universe_cache:
                universe_cache[cache_key] = _universe_frame(loop_ref, region)
            start, end = bounds
            expected = _expected_symbols(universe_cache[cache_key], start, end)
            seen = set()
            for path in marker.parent.glob("*.json"):
                if path.name == "_complete.json" or ".tmp." in path.name:
                    continue
                prefix = next((p for p in PREFIXES if path.name.startswith(p)), None)
                if prefix:
                    seen.add(path.name[len(prefix):-5])
            gap = sorted(set(expected) - seen)
            universe_counts[key]["groups"] += 1
            universe_counts[key]["expected"] += len(expected)
            universe_counts[key]["missing"] += len(gap)
            details[key]["universe_missing"].extend(f"{date_key}/{s}" for s in gap)
            for sym in gap:
                missing_symbols.append({
                    "source": src,
                    "type": typ,
                    "date_key": date_key,
                    "symbol": sym,
                    "date_args": date_args_for(start, end),
                })

    report: list[dict[str, Any]] = []
    for key in sorted(buckets):
        src, typ = key
        counts = buckets[key]
        report.append({
            "source": src,
            "type": typ,
            "records": {name: counts.get(name, 0) for name in PREFIXES},
            "done_no_raw": counts.get("done_no_raw", 0),
            "raw_no_done": counts.get("raw_no_done", 0),
            "empty_with_raw": counts.get("empty_with_raw", 0),
            "suspicious_empty": counts.get("suspicious_empty", 0),
            "attempts": dict(sorted(attempts[key].items())),
            "universe_groups": universe_counts[key].get("groups", 0),
            "universe_expected": universe_counts[key].get("expected", 0),
            "universe_missing": universe_counts[key].get("missing", 0),
            "examples": {name: values[:5] for name, values in details[key].items()},
        })

    # Repair payload is global (the shell consumer splits by source/type).
    # summary rows must be a copy without _payload, otherwise json.dumps sees
    # a cycle (report -> _payload -> summary -> report).
    payload = {
        "summary": [{k: v for k, v in row.items() if k != "_payload"} for row in report],
        "repair": {
            "backfill": sorted(backfill, key=lambda r: (r["source"], r["type"], r["date_key"], r["filename"])),
            "retry_fail": sorted(retry_fail, key=lambda r: (r["source"], r["type"], r["date_key"], r["filename"])),
            "missing_symbols": sorted(missing_symbols, key=lambda r: (r["source"], r["type"], r["date_key"], r["symbol"])),
        },
    }
    # --json / repair_fetch need the full (uncapped) repair list. Keep it out
    # of the per-row shape unless explicitly requested, so existing callers
    # that consume check() as a list of per-source rows are unaffected.
    if include_payload:
        for row in report:
            row["_payload"] = payload
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check-fetch", description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--source", default="")
    parser.add_argument("--type", dest="ftype", default="")
    parser.add_argument("--since", type=_date_arg, default="")
    parser.add_argument("--until", type=_date_arg, default="")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument("--max-examples", type=int, default=5)
    parser.add_argument("--jobs", type=int, default=4, help="parallel stat/json reads (default 4)")
    args = parser.parse_args(argv)

    rows = check(
        Path(args.root).resolve(), args.source, args.ftype,
        args.since, args.until, args.jobs, include_payload=True,
    )
    if args.json:
        # Emit the whole envelope once (summary + repair) instead of duplicating
        # the repair list inside every source/type row.
        envelope = rows[0]["_payload"] if rows else {
            "summary": [],
            "repair": {"backfill": [], "retry_fail": [], "missing_symbols": []},
        }
        print(json.dumps(envelope, ensure_ascii=False, indent=2))
    else:
        if not rows:
            print("no fetch units in scope")
        for row in rows:
            counts = row["records"]
            print(
                f"{row['source']}/{row['type']}: "
                f"done={counts['done.']} empty={counts['empty.']} "
                f"fail={counts['fail.']} skip={counts['skip.'] + counts['processed.']} "
                f"done_no_raw={row['done_no_raw']} raw_no_done={row['raw_no_done']} "
                f"empty_with_raw={row['empty_with_raw']} "
                f"suspicious_empty={row['suspicious_empty']} "
                f"universe_groups={row['universe_groups']} "
                f"universe_expected={row['universe_expected']} "
                f"universe_missing={row['universe_missing']} "
                f"attempts={row['attempts']}"
            )
            for name, examples in row["examples"].items():
                if examples:
                    print(f"  {name}: {', '.join(examples[: args.max_examples])}")
        payload = rows[0]["_payload"] if rows else None
        if payload:
            bf = len(payload["repair"]["backfill"])
            rf = len(payload["repair"]["retry_fail"])
            ms = len(payload["repair"]["missing_symbols"])
            print(f"REPAIR backfill={bf} retry_fail={rf} missing_symbols={ms}")
    # Non-zero for structural mismatches or a universe coverage gap; a fail.
    # record alone is a business outcome and belongs to the fetch batch.
    return 1 if any(
        row["done_no_raw"] or row["raw_no_done"] or row["empty_with_raw"]
        or row["universe_missing"] for row in rows
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
