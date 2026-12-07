"""slice_gate: a hist directory is sliceable only once its fetch group is whole."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from darwin_fetcher.share import slice_gate


def _clean_dir(root: Path, clean_type: str, source: str, date_key: str) -> Path:
    path = root / "data" / "clean" / clean_type / source / date_key
    path.mkdir(parents=True, exist_ok=True)
    for symbol in ("600000.SH", "600004.SH"):
        pd.DataFrame({"symbol": [symbol], "close": [1.0]}).to_parquet(path / f"{symbol}.parquet")
    return path


def _done_dir(root: Path, source: str, fetch_type: str, date_key: str) -> Path:
    path = root / "data" / "done" / "fetch" / source / fetch_type / date_key
    path.mkdir(parents=True, exist_ok=True)
    return path


def _marker(root: Path, source: str, fetch_type: str, date_key: str, expected: int, completed: int):
    path = _done_dir(root, source, fetch_type, date_key)
    (path / "_complete.json").write_text(
        json.dumps({"expected": expected, "completed": completed}), encoding="utf-8"
    )


@pytest.fixture()
def root(tmp_path: Path, monkeypatch) -> Path:
    from darwin_fetcher import config

    config.load_config()
    _clean_dir(tmp_path, "stk_ohlcv", "tushare", "20241204_20241204")
    return tmp_path


def test_incomplete_without_marker(root: Path):
    _done_dir(root, "tushare", "stock_hist", "20241204_20241204")
    bad = slice_gate.incomplete(root, "hist")
    assert [(c.clean_type, c.date_key) for c in bad] == [("stk_ohlcv", "20241204_20241204")]


def test_complete_with_matching_marker(root: Path):
    _marker(root, "tushare", "stock_hist", "20241204_20241204", 300, 300)
    assert slice_gate.incomplete(root, "hist") == []


def test_marker_with_fewer_completed_than_expected_blocks(root: Path):
    """A group that lost symbols must not look sliceable."""
    _marker(root, "tushare", "stock_hist", "20241204_20241204", 300, 120)
    assert slice_gate.incomplete(root, "hist")


def test_untouched_producers_do_not_block(root: Path):
    """stk_ohlcv has two producers; only the one that ran for this key gates.

    stock_daily never ran for a range date_key, so requiring its marker would
    make a stock_hist-only backfill unsliceable forever.
    """
    _marker(root, "tushare", "stock_hist", "20241204_20241204", 2, 2)
    assert slice_gate.incomplete(root, "hist") == []


def test_tail_marker_counts_as_complete_whatever_the_verdicts(root: Path):
    """v2 marker: the walk reached the tail, even if some units failed."""
    path = _done_dir(root, "tushare", "stock_hist", "20241204_20241204")
    (path / "_complete.json").write_text(
        json.dumps({"marker_version": 2, "scope": "tail", "planned": 300, "ok": 297,
                    "fail": 3, "tail_item": "600015.SH"}),
        encoding="utf-8",
    )
    assert slice_gate.incomplete(root, "hist") == []


def test_cross_section_clean_type_is_never_gated(tmp_path: Path):
    """No loop func = written whole in one pass = nothing to wait for."""
    # stk_fundamental is fed by a cross-section type (no loop).
    target = _clean_dir(tmp_path, "stk_fundamental", "tushare", "20241204")
    for path in target.glob("*.parquet"):
        path.unlink()
    (target / "20241204.parquet").write_bytes(b"x")
    assert slice_gate.producers("stk_fundamental", "tushare") == []
    assert slice_gate.incomplete(tmp_path, "hist") == []


def test_no_fetch_bookkeeping_passes_through(root: Path):
    """Fixtures / manual clean runs have no done tree: judge nothing."""
    assert slice_gate.incomplete(root, "hist") == []
