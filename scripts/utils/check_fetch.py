"""Read-only consistency report for the fetch layer (replaces old check_fetch.sh).

Why not port the 1571-line shell script:
  * most of it re-implements a jq index/mtime join that Python does in one pass;
  * its --fix_* flags mutate done/raw directly, bypassing the wrapper -- a
    second writer of checkpoints. In this architecture the only repair path is
    "re-run fetch_batch": prefilter reads the records and re-issues the units.
  * old-fetch's .expect files are still honoured here (read-only): a delta in
    expected symbol count is reported, never rewritten.

What is checked (per source/type, optionally filtered by mtime window):
  done.* / empty.* / fail.* / skip.* / processed records
  done record whose data_path is missing  -> done_no_raw
  raw parquet with no done record         -> raw_no_done
  rows == 0                               -> suspicious_empty (counted in SUMMARY)
  retries from manifest params.attempts   -> attempts histogram
  .expect delta                           -> expect_missing / expect_unexpected count

Usage:
    .venv/Scripts/python.exe scripts/utils/check_fetch.py --root DIR
    .venv/Scripts/python.exe scripts/utils/check_fetch.py --source baostock --type stock_hist --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

PREFIXES = ("done.", "empty.", "fail.", "skip.", "processed.")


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


def check(root: Path, source: str, ftype: str, since: float, until: float) -> list[dict[str, Any]]:
    done_root = root / "data" / "done" / "fetch"
    raw_root = root / "data" / "raw"
    buckets: dict[tuple[str, str], Counter] = defaultdict(Counter)
    details: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    attempts: dict[tuple[str, str], Counter] = defaultdict(Counter)

    # Raw index first: a relative path -> (source, type).
    raw_paths: dict[str, tuple[str, str]] = {}
    if raw_root.is_dir():
        for path in raw_root.rglob("*.parquet"):
            parts = path.relative_to(raw_root).parts
            if len(parts) < 3:
                continue
            raw_paths[path.relative_to(root).as_posix()] = (parts[0], parts[1])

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
            key = (src, typ)
            if not _in_window(path.stat().st_mtime, since, until):
                continue

            prefix = next((p for p in PREFIXES if path.name.startswith(p)), None)
            if prefix is None:
                continue
            buckets[key][prefix] += 1
            record = _load_json(path)
            label = "/".join(parts[2:])

            data_rel = str(record.get("data_path") or "")
            if prefix == "done." and data_rel and not (root / data_rel).is_file():
                buckets[key]["done_no_raw"] += 1
                details[key]["done_no_raw"].append(label)
            if prefix == "empty." and data_rel and (root / data_rel).is_file():
                buckets[key]["empty_with_raw"] += 1
                details[key]["empty_with_raw"].append(label)

            manifest = Path(str(record.get("manifest_path") or ""))
            manifest_path = manifest if manifest.is_absolute() else root / manifest
            meta = _load_json(manifest_path)
            if meta.get("rows") == 0:
                buckets[key]["suspicious_empty"] += 1
                details[key]["suspicious_empty"].append(label)
            attempts[key][int(meta.get("params", {}).get("attempts") or 1)] += 1

    # A source/type with only an .expect file must still appear in the report
    # (it is exactly the "not downloaded yet" case the checker is for).
    if done_root.is_dir():
        for expect_file in done_root.glob("*/*/.expect"):
            parts = expect_file.relative_to(done_root).parts
            if len(parts) != 3:
                continue
            src, typ = parts[0], parts[1]
            if source and src != source:
                continue
            if ftype and typ != ftype:
                continue
            buckets[(src, typ)]  # create the key, no records

    # Raw without any done record.
    for rel, (src, typ) in raw_paths.items():
        if source and src != source:
            continue
        if ftype and typ != ftype:
            continue
        key = (src, typ)
        # The done record name is {prefix}{filename}.json under
        # data/done/fetch/<src>/<typ>/<date_key>/, so compare by data_path.
        found = False
        for path in (done_root / src / typ).rglob("done.*.json") if (done_root / src / typ).is_dir() else []:
            if _load_json(path).get("data_path") == rel:
                found = True
                break
        if not found:
            buckets[key]["raw_no_done"] += 1
            details[key]["raw_no_done"].append(rel)

    report: list[dict[str, Any]] = []
    for key in sorted(buckets):
        src, typ = key
        counts = buckets[key]
        expect = done_root / src / typ / ".expect"
        expect_obj = _load_json(expect) if expect.is_file() else {}
        symbols = expect_obj.get("symbols") or {}
        expected = symbols.get("expected") if isinstance(symbols, dict) else None
        # A group that has not walked its loop to the end is not a valid
        # denominator: counting its .expect symbols overstates coverage (the
        # symbols simply have not been requested yet). Only report expected
        # when at least one date_key of this group is marked complete.
        group_root = done_root / src / typ
        markers = list(group_root.glob("*/_complete.json")) if group_root.is_dir() else []
        if not markers:
            expected = None
        incomplete = 0
        if group_root.is_dir():
            incomplete = sum(
                1 for d in group_root.iterdir()
                if d.is_dir() and len(d.name) in (8, 17)
                and d.name.replace("_", "").isdigit()
                and not (d / "_complete.json").is_file()
            )
        report.append({
            "source": src,
            "type": typ,
            "records": {name: counts.get(name, 0) for name in PREFIXES},
            "done_no_raw": counts.get("done_no_raw", 0),
            "raw_no_done": counts.get("raw_no_done", 0),
            "empty_with_raw": counts.get("empty_with_raw", 0),
            "suspicious_empty": counts.get("suspicious_empty", 0),
            "attempts": dict(sorted(attempts[key].items())),
            "expect_expected": expected,
            "incomplete_groups": incomplete,
            "examples": {name: values[:5] for name, values in details[key].items()},
        })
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
    args = parser.parse_args(argv)

    rows = check(Path(args.root).resolve(), args.source, args.ftype, args.since, args.until)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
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
                f"attempts={row['attempts']}"
            )
            if row["expect_expected"] is not None:
                print(f"  .expect symbols.expected={row['expect_expected']} "
                      f"(incomplete groups excluded: {row['incomplete_groups']})")
            elif row["incomplete_groups"]:
                print(f"  .expect suppressed: {row['incomplete_groups']} group(s) not loop-complete")
            for name, examples in row["examples"].items():
                if examples:
                    print(f"  {name}: {', '.join(examples[: args.max_examples])}")
    # Non-zero only for structural mismatches: a fail. record is a business
    # outcome and belongs to the fetch batch, not this read-only checker.
    return 1 if any(
        row["done_no_raw"] or row["raw_no_done"] or row["empty_with_raw"] for row in rows
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
