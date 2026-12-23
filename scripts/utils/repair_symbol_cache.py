"""Rebuild the darwin_symbols cache when an upstream duplicate blocks refresh.

``darwin_symbols.cache.refresh`` concatenates tickflow base rows, an ohlcvault
fill and static constants, then enforces uniqueness on ``symbol``. When an
upstream feed returns a duplicated key (observed: ``01523.HK``), schema
validation fails; with no usable cache, ``get_symbols`` raises
``SymbolsCacheError`` and every ``--symbols auto`` batch row collapses to zero
items.

This utility performs the same rebuild but drops duplicate symbol keys before
validation (static constants win over provider rows), then writes the cache
atomically with a fresh manifest. Report-only by default; ``--apply`` writes.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from darwin_symbols import cache, constants, schema, sources


def rebuild(*, apply: bool = False, skip_ohlcvault: bool = False) -> dict[str, Any]:
    """Return a report dict; write the cache only when ``apply`` is True."""
    raw_tickflow = sources.fetch_tickflow()
    base = sources.normalize_tickflow(raw_tickflow)
    sources_list = ["tickflow"]

    fill = None
    if not skip_ohlcvault:
        raw_ov = sources.fetch_ohlcvault()
        if not raw_ov.empty:
            fill = sources.normalize_ohlcvault(raw_ov)
            sources_list.append("ohlcvault")

    if fill is not None:
        base = sources.fill_from_ohlcvault(base, fill)

    static = constants.build_static_frame()
    # Static constants last + keep="last" so curated codes win over providers.
    merged = pd.concat([base, static], ignore_index=True)
    before = len(merged)
    merged = merged.drop_duplicates(subset=["symbol"], keep="last")
    duplicates = before - len(merged)
    merged = merged[list(schema.SYMBOL_COLUMNS)].astype("string")
    schema.validate_symbols_frame(merged)
    sources_list.append("static")

    manifest = {
        "schema_version": cache.SCHEMA_VERSION,
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": sources_list,
        "counts": {"rows": len(merged), "duplicates_removed": duplicates},
        "version": "0.1.0",
    }

    if apply:
        lock_path = cache.cache_paths()[3]
        with cache._FileLock(lock_path):
            cache._write_atomic(merged, manifest)

    return {
        "cache_dir": str(cache.CACHE_DIR),
        "rows": len(merged),
        "duplicates_removed": duplicates,
        "as_of": manifest["as_of"],
        "applied": apply,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the rebuilt cache")
    parser.add_argument(
        "--skip-ohlcvault", action="store_true",
        help="skip the ohlcvault fill step",
    )
    args = parser.parse_args(argv)
    try:
        report = rebuild(apply=args.apply, skip_ohlcvault=args.skip_ohlcvault)
    except Exception as exc:  # noqa: BLE001 - operational tool, print actionable error
        print(f"symbol cache repair failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    status = "WRITTEN" if report["applied"] else "DRY-RUN (no files written)"
    print(
        f"{status}: {report['cache_dir']} rows={report['rows']} "
        f"duplicates_removed={report['duplicates_removed']} as_of={report['as_of']}"
    )
    if not report["applied"]:
        print("Pass --apply to write the cache.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
