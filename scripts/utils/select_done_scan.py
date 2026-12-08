#!/usr/bin/env python
#scripts/utils/select_done_scan.py
"""One-shot scan of data/done/select: every select done -> (date, ct, mtime).

Usage:
    python scripts/utils/select_done_scan.py
    python scripts/utils/select_done_scan.py --base_dir data/done/select

Output (stdout, TSV, one line each):
    {date}\\t{ct}\\t{input_latest_mtime}

Notes:
    - scans data/done/select/{date}/
    - {ct}.json        -> its input_latest_mtime; missing -> 0 (conservative:
                         treated as "must run")
    - fail.{ct}.json   -> 0 (failed, must re-run)
    - skip.{ct}.json   -> SKIP_MTIME (the far-future sentinel, never runs)
    - sorted: date DESC, ct ASC (date is the outer loop)

SKIP_MTIME:
    The sentinel for skip.* meaning "never re-run". It is the epoch of
    9999-12-31 23:59:59 UTC. The stage-1 diff test is
    "max_mtime > input_latest_mtime -> run", so SKIP_MTIME can never satisfy it.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple

#: Sentinel for skip.*: the epoch of 9999-12-31 23:59:59 UTC.
SKIP_MTIME = int(datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc).timestamp())


def scan_select_done(base_dir: Path) -> List[Tuple[str, str, int]]:
    """Scan the select done tree -> [(date, ct, input_latest_mtime)].

    Sorted date DESC, ct ASC.
    """
    if not base_dir.is_dir():
        return []

    results: List[Tuple[str, str, int]] = []

    for date_dir in base_dir.iterdir():
        if not date_dir.is_dir():
            continue
        date = date_dir.name
        if not (len(date) == 8 and date.isdigit()):
            continue

        for f in date_dir.glob("*.json"):
            name = f.name

            # skip.{ct}.json -> SKIP_MTIME (never runs)
            if name.startswith("skip."):
                ct = name[5:-5] if name.endswith(".json") else name[5:]
                if ct:
                    results.append((date, ct, SKIP_MTIME))
                continue

            # fail.{ct}.json -> 0 (always runs)
            if name.startswith("fail."):
                ct = name[5:-5] if name.endswith(".json") else name[5:]
                if ct:
                    results.append((date, ct, 0))
                continue

            # {ct}.json
            try:
                with open(f, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
            except Exception as e:
                print(f"WARNING: cannot read {f}: {e}", file=sys.stderr)
                continue

            if not isinstance(data, dict):
                continue

            ct = data.get("clean_type", "")
            if not ct:
                ct = name[:-5] if name.endswith(".json") else name
            if not ct:
                continue

            mtime = data.get("input_latest_mtime")
            if mtime is None:
                mtime_int = 0
            else:
                try:
                    mtime_int = int(float(mtime))
                except (TypeError, ValueError):
                    mtime_int = 0

            results.append((date, ct, mtime_int))

    # date DESC, ct ASC.
    results.sort(key=lambda x: x[0], reverse=True)
    results.sort(key=lambda x: x[1])
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan the select done tree -> (date, ct, input_latest_mtime)"
    )
    parser.add_argument(
        "--base-dir", "--base_dir",
        default=None,
        help="select done directory (default data/done/select)",
    )
    args = parser.parse_args()

    base_dir = Path(args.base_dir) if args.base_dir else Path("data/done/select")
    results = scan_select_done(base_dir)
    for date, ct, mtime in results:
        print(f"{date}\t{ct}\t{mtime}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
