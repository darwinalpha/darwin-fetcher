"""Slice gate: which hist clean directories may be sliced yet?

A hist fetch group (source, type, date_key) writes one file per symbol. Until
the *last* symbol is in, the directory is a partial market: slicing it produces
a day file that looks perfectly valid but is missing symbols, and every
downstream stage then believes the market had fewer instruments that day.

The fetch batch therefore drops ``_complete.json`` next to the done records of
a fully finished group (``data/done/fetch/<src>/<type>/<date_key>/``). This
helper answers, for the directories slice_hist.sh is about to process:

    complete   -- every producing fetch type is marked complete
    incomplete -- at least one producer is missing its marker (not started,
                  still running, or has failed symbols)

CLI (one process for the whole run, not one per directory)::

    python -m darwin_fetcher.share.slice_gate --root R --mode hist
    -> prints "incomplete\t<clean_type>\t<source>\t<date_key>" lines
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Iterator, NamedTuple


class Candidate(NamedTuple):
    clean_type: str
    source: str
    date_key: str


def _iter_clean_dirs(clean_base: Path, mode: str) -> Iterator[Candidate]:
    if not clean_base.is_dir():
        return
    for clean_type_dir in sorted(clean_base.iterdir()):
        if not clean_type_dir.is_dir():
            continue
        for source_dir in sorted(clean_type_dir.iterdir()):
            if not source_dir.is_dir():
                continue
            for date_dir in sorted(source_dir.iterdir()):
                if not date_dir.is_dir():
                    continue
                key = date_dir.name
                is_range = "_" in key
                if mode == "hist" and not is_range:
                    continue
                if mode == "single" and is_range:
                    continue
                # A single merged file means there was nothing to slice.
                if (date_dir / f"{key}.parquet").is_file():
                    continue
                yield Candidate(clean_type_dir.name, source_dir.name, key)


def producers(clean_type: str, source: str) -> list[str]:
    """Loop-driven fetch types that can map to this clean type for this source.

    Only a loop type writes N symbol files for one date dimension, and only such
    a group can be "partially downloaded". A cross-section type (no ``loop``)
    writes its whole day in one file, so there is nothing to wait for and no
    marker to look for -- that is the gate criterion: **has a loop func**.
    """
    from .. import config

    config.load_config()
    found: list[str] = []
    for fetch_type in config.list_types(source):
        try:
            if not config.type_config(source, fetch_type).get("loop"):
                continue
            mapped = config.clean_map_for(source, fetch_type)
        except Exception:  # noqa: BLE001 - a broken type must not gate others
            continue
        if clean_type in mapped:
            found.append(fetch_type)
    return found


def is_complete(root: Path, source: str, fetch_type: str, date_key: str) -> bool:
    marker = root / "data" / "done" / "fetch" / source / fetch_type / date_key / "_complete.json"
    if not marker.is_file():
        return False
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    # v2 ("tail"): written when the loop reached its last two items -- any
    # verdict counts (done/empty/skip/fail), because the point is "the walk is
    # over", not "everything succeeded". Delisted symbols never return rows and
    # a permanent failure would otherwise block slicing forever; a later
    # correction adds a newer file and slice_hist's freshness test re-slices.
    if payload.get("marker_version", 1) >= 2 or payload.get("scope") == "tail":
        return True
    # v1 (count based, retired): keep reading it so old markers stay valid.
    return int(payload.get("expected") or 0) > 0 and payload.get("completed") == payload.get(
        "expected"
    )


def incomplete(root: Path, mode: str, clean_types: set[str] | None = None) -> list[Candidate]:
    bad: list[Candidate] = []
    for candidate in _iter_clean_dirs(root / "data" / "clean", mode):
        if clean_types and candidate.clean_type not in clean_types:
            continue
        ftypes = producers(candidate.clean_type, candidate.source)
        if not ftypes:
            # No loop type feeds this clean type: it is written whole in one
            # pass, so there is no "half a market" state to guard against.
            continue
        # Only the producers that actually ran for this date_key matter: a
        # clean type can be fed by several fetch types (stk_ohlcv <- stock_daily
        # and stock_hist), and requiring all of them would make a stock_hist-only
        # backfill unsliceable forever. A producer "ran" when the batch left a
        # done directory for exactly this date_key.
        active = [
            ft for ft in ftypes
            if (root / "data" / "done" / "fetch" / candidate.source / ft / candidate.date_key).is_dir()
        ]
        if not active:
            # No fetch bookkeeping at all: nothing to gate on (fixtures, manual
            # clean runs), so let it through rather than block silently.
            continue
        if not all(is_complete(root, candidate.source, ft, candidate.date_key) for ft in active):
            bad.append(candidate)
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="slice-gate", description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--mode", default="hist", choices=["hist", "single", "all"])
    parser.add_argument("--clean-type", default="", help="comma list")
    args = parser.parse_args(argv)

    wanted = {item for item in args.clean_type.split(",") if item} or None
    bad = incomplete(Path(args.root).resolve(), "all" if args.mode == "all" else args.mode, wanted)
    for candidate in bad:
        print(f"incomplete\t{candidate.clean_type}\t{candidate.source}\t{candidate.date_key}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
