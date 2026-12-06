#!/usr/bin/env python
#scripts/utils/derive_deps_scan.py
"""Scan the mounted derive contracts: every derived ct -> its dependency rows.

Usage:
    python scripts/utils/derive_deps_scan.py [--root DIR]

Output (stdout, TSV, one line each):
    {ct}\\t{exchange}\\t{dep_ct}\\t{lags}\\t{source}

    - ct:      derived clean type (a selector.select_type entry with depends_on)
    - exchange: the ct's exchange (default SSE, from the contract)
    - dep_ct:  depends_on clean_type (aggregated per ct)
    - lags:    the dep's lag list, comma separated ascending (e.g. "0,1")
    - source:  whether this dep is the base table (source: true) -> 1/0

Sorted: ct ASC, dep_ct ASC.

The derive batch joins this against the select done scan (D2 side): for each
derived ct the task dates come from the base dep's select-done dates, and the
freshness mtime is the max dep mtime across the declared (dep_ct, lag) pairs
(lag 1 resolves through the previous-trade-date map).

Config is read through darwin_config (the derive.d files are mounted under
selector.select_type with imports/merge), never by json.load-ing single files.
"""

import argparse
import sys
from typing import Any, Dict, List, Tuple

from darwin_fetcher import config

DEFAULT_EXCHANGE = "SSE"


def _parse_depends_on(
    depends_on: List[Dict[str, Any]],
) -> List[Tuple[str, List[int], bool]]:
    """Aggregate depends_on entries per dep clean type.

    Returns [(dep_ct, [lags ascending], has_source), ...] sorted by dep_ct.
    """
    agg: Dict[str, Dict[str, Any]] = {}
    for dep in depends_on:
        if not isinstance(dep, dict):
            continue
        dep_ct = dep.get("clean_type")
        if not dep_ct:
            continue
        try:
            lag = int(dep.get("lag", 0) or 0)
        except (TypeError, ValueError):
            continue
        if dep_ct not in agg:
            agg[dep_ct] = {"lags": set(), "source": False}
        agg[dep_ct]["lags"].add(lag)
        if dep.get("source", False):
            agg[dep_ct]["source"] = True

    return [
        (dep_ct, sorted(agg[dep_ct]["lags"]), bool(agg[dep_ct]["source"]))
        for dep_ct in sorted(agg)
    ]


def scan_derive_deps() -> List[Tuple[str, str, str, str, int]]:
    """Scan mounted derive contracts -> [(ct, exchange, dep_ct, lags, source)]."""
    results: List[Tuple[str, str, str, str, int]] = []
    for ct in config.list_derive_types():
        cfg = config.derive_contract(ct)
        if not isinstance(cfg, dict):
            continue
        depends_on = cfg.get("depends_on") or []
        if not depends_on:
            continue
        exchange = str(cfg.get("exchange") or DEFAULT_EXCHANGE)
        for dep_ct, lags, has_source in _parse_depends_on(depends_on):
            lags_str = ",".join(str(x) for x in lags)
            results.append((ct, exchange, dep_ct, lags_str, 1 if has_source else 0))
    results.sort(key=lambda item: (item[0], item[2]))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan derive contracts -> (ct, exchange, dep_ct, lags, source)"
    )
    parser.parse_args()

    try:
        config.load_config()
    except Exception as e:  # noqa: BLE001 - report and fail the scan
        print(f"config load failed: {e}", file=sys.stderr)
        return 1

    try:
        results = scan_derive_deps()
    except Exception as e:  # noqa: BLE001
        print(f"scan failed: {e}", file=sys.stderr)
        return 1

    for ct, ex, dep_ct, lags_str, source_int in results:
        print(f"{ct}\t{ex}\t{dep_ct}\t{lags_str}\t{source_int}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
