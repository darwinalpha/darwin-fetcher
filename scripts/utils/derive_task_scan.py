#!/usr/bin/env python
#scripts/utils/derive_task_scan.py
"""Stage-2 diff set: derive done vs its select dependencies.

Usage:
    python scripts/utils/derive_task_scan.py [--base_dir data/done/select]
        [--derive_base_dir data/done/derive] [--root .]
        [--clean-type stk_close] [--date 20261202,...]
        [--start-date D] [--end-date D] [--limit N] [--all]

Output (stdout, TSV, one line each):
    {date}\\t{ct}\\t{max_dep_mtime}

Logic (mirrors old-fetch's derive scan):
    For every derived ct that declares a base dep (source: true):
      candidate dates = the base dep's own select-done dates (a derived ct
                        cannot exist for a date its base does not cover)
      for each date:
        max_dep_mtime = max over every declared (dep_ct, lag):
            lag 0 -> dep's select-done mtime for `date`
            lag 1 -> dep's select-done mtime for the previous trade date
        run when max_dep_mtime > recorded derive mtime, or no record exists.
    skip. records scan as the far-future sentinel (never run); fail. as 0.

Why the base dep's dates and not "every select date": the base table is the
row source of the derive unit, so its coverage defines the unit's domain.
"""

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Import the two sibling scanners as modules (same directory).
sys.path.insert(0, str(Path(__file__).resolve().parent))

from derive_deps_scan import scan_derive_deps  # noqa: E402
from derive_done_scan import scan_derive_done  # noqa: E402
from select_done_scan import scan_select_done  # noqa: E402


def _compact(value: str) -> str:
    return str(value).replace("-", "").replace("/", "").strip()


def _contains(spec: str, value: str) -> bool:
    if not spec:
        return True
    return value in [item.strip() for item in spec.split(",") if item.strip()]


def _prev_trade_dates(dates: Set[str], exchange: str) -> Dict[str, str]:
    """Map each candidate date -> previous trade date (calendar-backed).

    Built in one calendar call over the whole span rather than per date: the
    span is small (the base dep's date coverage) and one call keeps this
    scanner O(1) in calendar I/O. Dates outside the exchange calendar get no
    entry, and a lag-1 dep on such a date simply contributes no mtime.
    """
    if not dates:
        return {}
    ordered = sorted(dates)
    try:
        from darwin_calendar import trading_days_in_range
    except Exception:  # noqa: BLE001 - calendar unavailable: no lag-1 mapping
        return {}

    first, last = ordered[0], ordered[-1]
    try:
        days = trading_days_in_range(
            f"{first[:4]}-{first[4:6]}-{first[6:8]}",
            f"{last[:4]}-{last[4:6]}-{last[6:8]}",
            exchange=exchange,
        )
    except Exception:  # noqa: BLE001 - unknown exchange / bad span
        return {}

    # trading_days_in_range returns descending compact dates.
    mapping: Dict[str, str] = {}
    for newer, older in zip(days, days[1:]):
        mapping[newer] = older
    return mapping


def scan_derive_tasks(
    select_done: List[Tuple[str, str, int]],
    derive_done: List[Tuple[str, str, int]],
    deps: List[Tuple[str, str, str, str, int]],
    *,
    clean_types: str = "",
    dates_spec: str = "",
    start_date: str = "",
    end_date: str = "",
    limit: int = 0,
    all_modes: bool = False,
) -> List[Tuple[str, str, int]]:
    """Compute the derive diff set -> [(date, ct, max_dep_mtime)]."""
    # select mtime lookup, and the date coverage per clean type.
    s_mtime: Dict[str, int] = {}
    s_dates: Dict[str, List[str]] = {}
    for date, ct, mtime in select_done:
        s_mtime[f"{ct}|{date}"] = mtime
        s_dates.setdefault(ct, []).append(date)

    d_mtime: Dict[str, int] = {}
    for date, ct, mtime in derive_done:
        d_mtime[f"{ct}|{date}"] = mtime

    # Per derived ct: exchange, [(dep_ct, [lags])], and its base dep.
    ct_exchange: Dict[str, str] = {}
    ct_deps: Dict[str, List[Tuple[str, List[int]]]] = {}
    ct_base: Dict[str, str] = {}
    for ct, exchange, dep_ct, lags_str, source_int in deps:
        ct_exchange[ct] = exchange
        lags = [int(x) for x in lags_str.split(",") if x.strip()]
        ct_deps.setdefault(ct, []).append((dep_ct, lags))
        if source_int == 1 and ct not in ct_base:
            ct_base[ct] = dep_ct

    start_c = _compact(start_date)
    end_c = _compact(end_date)

    tasks: List[Tuple[str, str, int]] = []
    for ct, base_ct in sorted(ct_base.items()):
        if not _contains(clean_types, ct):
            continue
        # Candidate dates: the base dep's coverage, sorted DESC.
        candidates = sorted(set(s_dates.get(base_ct, [])), reverse=True)
        prev_map = _prev_trade_dates(set(candidates), ct_exchange.get(ct, "SSE"))

        count = 0
        for date in candidates:
            if dates_spec and not _contains(dates_spec, date):
                continue
            if start_c and date < start_c:
                continue
            if end_c and date > end_c:
                continue

            max_mtime = 0
            for dep_ct, lags in ct_deps.get(ct, []):
                for lag in lags:
                    dep_date: Optional[str]
                    if lag == 0:
                        dep_date = date
                    else:
                        dep_date = prev_map.get(date)
                    if not dep_date:
                        continue
                    mtime = s_mtime.get(f"{dep_ct}|{dep_date}", 0)
                    if mtime > max_mtime:
                        max_mtime = mtime

            old = d_mtime.get(f"{ct}|{date}")
            if not all_modes and old is not None and max_mtime <= old:
                continue

            if limit > 0 and count >= limit:
                continue
            count += 1
            tasks.append((date, ct, max_mtime))

    # date DESC, ct ASC (same ordering convention as the stage-1 task list).
    tasks.sort(key=lambda item: item[0], reverse=True)
    tasks.sort(key=lambda item: item[1])
    return tasks


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stage-2 diff set: derive done vs select deps"
    )
    parser.add_argument("--base-dir", "--base_dir", default="data/done/select")
    parser.add_argument("--derive-base-dir", "--derive_base_dir", default="data/done/derive")
    parser.add_argument("--clean-type", default="")
    parser.add_argument("--date", default="")
    parser.add_argument("--start-date", default="")
    parser.add_argument("--end-date", default="")
    parser.add_argument("--limit", default="0")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()

    select_done = scan_select_done(Path(args.base_dir))
    derive_done = scan_derive_done(Path(args.derive_base_dir))
    try:
        from darwin_fetcher import config as fetcher_config

        fetcher_config.load_config()
        deps = scan_derive_deps()
    except Exception as e:  # noqa: BLE001
        print(f"derive deps scan failed: {e}", file=sys.stderr)
        return 1

    try:
        limit = int(args.limit)
    except (TypeError, ValueError):
        limit = 0

    tasks = scan_derive_tasks(
        select_done,
        derive_done,
        deps,
        clean_types=args.clean_type,
        dates_spec=args.date,
        start_date=args.start_date,
        end_date=args.end_date,
        limit=limit,
        all_modes=args.all,
    )
    for date, ct, mtime in tasks:
        print(f"{date}\t{ct}\t{mtime}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
