#!/usr/bin/env python
#scripts/utils/select_deps_scan.py
"""Scan derive.d/*.json depends_on -> the derived ct dependency table.

Usage:
    python scripts/utils/select_deps_scan.py

Output (stdout, TSV, one line each):
    {st}\\t{exchange}\\t{dep_st}\\t{lags}\\t{source}

    - st:       the derived ct (a derive.d/{st}.json carrying depends_on)
    - exchange: st's exchange (default SSE)
    - dep_st:   a depends_on clean_type (deduplicated)
    - lags:     that dep_st's lag list (comma separated, ascending, e.g. "0,1")
    - source:   whether that dep_st has source: true (1=base table / 0=no)

Sorted st ASC, dep_st ASC.

The derive batch consumes this to compute, per (st, date), the max mtime over
its dependencies and diff it against the st's own done record. The derive
stage itself is not implemented yet, so today this script only has config to
read; it stays a pure scan so the batch can run as soon as the derive stage
lands.
"""

import sys
from pathlib import Path
from typing import Dict, List, Tuple

from darwin_fetcher import config

DEFAULT_EXCHANGE = "SSE"


def _parse_depends_on(st: str, depends_on: List[Dict]) -> List[Tuple[str, List[int], bool]]:
    """Parse depends_on, aggregated per dep_st.

    Returns [(dep_st, [lag0, lag1, ...], has_source), ...] (sorted by dep_st).
    """
    agg: Dict[str, Dict] = {}
    for dep in depends_on:
        if not isinstance(dep, dict):
            continue
        dep_ct = dep.get("clean_type")
        if not dep_ct:
            continue
        lag = int(dep.get("lag", 0) or 0)
        source = bool(dep.get("source", False))

        if dep_ct not in agg:
            agg[dep_ct] = {"lags": set(), "source": False}
        agg[dep_ct]["lags"].add(lag)
        if source:
            agg[dep_ct]["source"] = True

    result: List[Tuple[str, List[int], bool]] = []
    for dep_ct in sorted(agg.keys()):
        lags = sorted(agg[dep_ct]["lags"])
        result.append((dep_ct, lags, agg[dep_ct]["source"]))
    return result


def scan_select_deps() -> List[Tuple[str, str, str, str, int]]:
    """Scan derive.d/*.json -> [(st, exchange, dep_st, lags_str, source_int), ...]."""
    results: List[Tuple[str, str, str, str, int]] = []

    for st in config.list_select_types():
        cfg = config.select_contract(st)
        if not isinstance(cfg, dict):
            continue

        depends_on = cfg.get("depends_on") or []
        if not depends_on:
            continue

        exchange = cfg.get("exchange") or DEFAULT_EXCHANGE
        exchange = str(exchange)

        for dep_ct, lags, has_source in _parse_depends_on(st, depends_on):
            lags_str = ",".join(str(x) for x in lags)
            source_int = 1 if has_source else 0
            results.append((st, exchange, dep_ct, lags_str, source_int))

    results.sort(key=lambda x: (x[0], x[2]))
    return results


def main() -> int:
    try:
        config.load_config()
    except Exception as e:
        print(f"config load failed: {e}", file=sys.stderr)
        return 1

    try:
        results = scan_select_deps()
    except Exception as e:
        print(f"scan failed: {e}", file= sys.stderr)
        return 1

    for st, ex, dep_ct, lags_str, source_int in results:
        print(f"{st}\t{ex}\t{dep_ct}\t{lags_str}\t{source_int}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
