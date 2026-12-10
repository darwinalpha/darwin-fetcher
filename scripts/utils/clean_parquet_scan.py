#!/usr/bin/env python
#scripts/utils/clean_parquet_scan.py
"""One-shot scan of data/clean/: every ct's parquet -> (date, ct, max_mtime).

Usage:
    python scripts/utils/clean_parquet_scan.py
    python scripts/utils/clean_parquet_scan.py --base_dir data/clean
    python scripts/utils/clean_parquet_scan.py --clean_type stk_ohlcv

Output (stdout, TSV, one line each):
    {date}\\t{ct}\\t{max_mtime}

Notes:
    - scans data/clean/{ct}/{source}/{date_key}/*.parquet
    - max_mtime = max parquet mtime in that directory (epoch seconds, integer)
    - single-day date_key (20260707): date = date_key
    - range date_key (19901219_20260731): expanded into that range's trade
      dates
    - multiple date_keys covering one date: the max mtime wins
    - only (date, ct) pairs that have data are emitted
    - sorted: date DESC, ct ASC

The select batch consumes this as the "E" side of its newer-than-done diff
(the done side is select_done_scan.py). Expanding a 36-year range into every
trade date is exactly what the time-slice cache exists for: select reads one
day file per (date, ct), and this scan tells the batch which (date, ct) units
are newer than their done record.
"""

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from darwin_calendar import get_calendar
from darwin_fetcher import config

DEFAULT_EXCHANGE = "SSE"


def _exchange_for_clean_type(ct: str) -> str:
    """Resolve the trading calendar exchange for a clean type from config."""
    cfg = config.clean_type_config(ct)
    exchange = cfg.get("exchange") if isinstance(cfg, dict) else None
    return str(exchange) if exchange else DEFAULT_EXCHANGE


def _max_parquet_mtime(dir_path: Path) -> int:
    """Max *.parquet mtime (epoch seconds) in a directory, 0 when none."""
    if not dir_path.is_dir():
        return 0
    mtimes: List[int] = []
    try:
        for entry in os.scandir(dir_path):
            if not entry.is_file():
                continue
            if not entry.name.endswith(".parquet"):
                continue
            try:
                mtimes.append(int(entry.stat().st_mtime))
            except OSError:
                continue
    except OSError:
        return 0
    return max(mtimes) if mtimes else 0


def _expand_date_key(date_key: str, exchange: str) -> List[str]:
    """Expand a date_key into compact YYYYMMDD trade dates.

    - single day (20260707): [date_key]
    - range (19901219_20260731): the exchange calendar's sessions in range
    - unparsable / empty: []
    """
    if not date_key:
        return []
    if "_" not in date_key:
        return [date_key.replace("-", "")]

    start, _, end = date_key.partition("_")
    if not start or not end:
        return []
    try:
        cal = get_calendar(exchange or DEFAULT_EXCHANGE)
        dates = cal.sessions_in_range(start, end)
    except Exception as e:
        print(
            f"WARNING: expanding {date_key} (exchange={exchange}) failed: {e}",
            file=sys.stderr,
        )
        return []
    # str(Timestamp) keeps " 00:00:00"; strftime gives the compact day only.
    return [str(d.strftime("%Y%m%d")) for d in dates]


def _list_clean_types(base_dir: Path) -> List[str]:
    """data/clean/ subdirectory names (cts)."""
    if not base_dir.is_dir():
        return []
    return sorted(e.name for e in os.scandir(base_dir) if e.is_dir())


def scan_clean_parquets(
    base_dir: Path,
    clean_type_filter: Optional[str] = None,
) -> List[Tuple[str, str, int]]:
    """Scan every parquet under data/clean -> [(date, ct, max_mtime)].

    Sorted date DESC, ct ASC.
    """
    if not base_dir.is_dir():
        return []

    cts = _list_clean_types(base_dir)
    if clean_type_filter:
        cts = [ct for ct in cts if ct == clean_type_filter]
    if not cts:
        return []

    agg: Dict[Tuple[str, str], int] = {}

    for ct in cts:
        ct_dir = base_dir / ct
        if not ct_dir.is_dir():
            continue
        exchange = _exchange_for_clean_type(ct)

        for source_entry in os.scandir(ct_dir):
            if not source_entry.is_dir():
                continue
            source_dir = Path(source_entry.path)

            for dk_entry in os.scandir(source_dir):
                if not dk_entry.is_dir():
                    continue
                date_key = dk_entry.name
                dk_dir = Path(dk_entry.path)

                mtime = _max_parquet_mtime(dk_dir)
                if mtime <= 0:
                    continue

                for d in _expand_date_key(date_key, exchange):
                    key = (ct, d)
                    if mtime > agg.get(key, 0):
                        agg[key] = mtime

    results: List[Tuple[str, str, int]] = [(d, ct, mt) for (ct, d), mt in agg.items()]
    results.sort(key=lambda x: x[1])  # ct ASC
    results.sort(key=lambda x: x[0], reverse=True)  # date DESC (stable)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan every clean parquet -> (date, ct, max_mtime)"
    )
    parser.add_argument(
        "--base-dir", "--base_dir",
        default=None,
        help="data/clean directory (default data/clean)",
    )
    parser.add_argument(
        "--clean-type", "--clean_type",
        default=None,
        help="only this clean type (default: all)",
    )
    args = parser.parse_args()

    try:
        config.load_config()
    except Exception as e:  # noqa: BLE001 - fall back to DEFAULT_EXCHANGE when config unavailable
        print(f"WARNING: config load failed, using {DEFAULT_EXCHANGE}: {e}", file=sys.stderr)

    base_dir = Path(args.base_dir) if args.base_dir else Path("data/clean")
    results = scan_clean_parquets(base_dir, clean_type_filter=args.clean_type)
    for date, ct, mtime in results:
        print(f"{date}\t{ct}\t{mtime}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
