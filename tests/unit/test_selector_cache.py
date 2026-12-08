"""Cache enumeration: an unsliced hist directory must not fail the date.

hist is a validation input. While a backfill is still filling symbols its slice
cache does not exist yet -- that is the normal state, not an error. Excluding
the directory and continuing lets daily data drive select/derive every day, and
once the cache appears the input fingerprint changes and select re-runs by
itself (which is how a missed day gets repaired).
"""

from __future__ import annotations

import json
from pathlib import Path

from darwin_fetcher import config, selector


def test_build_policy_uses_arbitration_config(monkeypatch):
    monkeypatch.setattr(config, "select_tolerance", lambda: {"abs": 0.02, "rel": 0.002})
    monkeypatch.setattr(config, "select_on_conflict", lambda: "null_if_conflict")
    monkeypatch.setattr(config, "select_intra_penalty", lambda: 0.75)
    monkeypatch.setattr(config, "select_min_lineages_for_consensus", lambda: 3)

    policy = selector._build_policy("stk_ohlcv")

    assert policy.on_conflict == "null_if_conflict"
    assert policy.tolerance.abs == 0.02
    assert policy.tolerance.rel == 0.002
    assert policy.intra_penalty == 0.75
    assert policy.min_lineages_for_consensus == 3


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"parquet-stub")
    return path


def _single_day_dir(root: Path, ct: str, source: str, day: str) -> None:
    _touch(root / "data" / "clean" / ct / source / day / f"{day}.parquet")


def _range_dir(root: Path, ct: str, source: str, key: str, symbols: int = 2) -> None:
    for index in range(symbols):
        _touch(root / "data" / "clean" / ct / source / key / f"60000{index}.SH.parquet")


def _cache_marker(root: Path, ct: str, source: str, key: str, day: str) -> Path:
    cache = root / "data" / "cache" / ct / source / key
    _touch(cache / f"{day}.parquet")
    (cache / "_slice.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "clean_type": ct,
                "source": source,
                "date_key": key,
                "rows_by_date": {day: 10},
            }
        ),
        encoding="utf-8",
    )
    return cache


def _enumerate(root: Path):
    stats = selector.new_cache_stats()
    inputs = selector._enumerate_inputs(
        "stk_ohlcv",
        "20241204",
        root / "data" / "clean",
        root / "data" / "cache",
        stats,
    )
    return inputs, stats


def test_unsliced_range_dir_is_excluded_and_the_date_still_selects(tmp_path: Path):
    _single_day_dir(tmp_path, "stk_ohlcv", "baostock", "20241204")
    _range_dir(tmp_path, "stk_ohlcv", "tushare", "20241201_20241204")  # no cache

    inputs, stats = _enumerate(tmp_path)

    assert [item["source"] for item in inputs] == ["baostock"]
    assert stats["unsliced"] == ["tushare/20241201_20241204"]
    assert stats["unusable"] == []


def test_sliced_range_dir_is_used(tmp_path: Path):
    _range_dir(tmp_path, "stk_ohlcv", "tushare", "20241201_20241204")
    _cache_marker(tmp_path, "stk_ohlcv", "tushare", "20241201_20241204", "20241204")

    inputs, stats = _enumerate(tmp_path)

    assert [item["cat"] for item in inputs] == ["cache"]
    assert stats["hit"] == 1
    assert stats["unsliced"] == []


def test_broken_cache_is_still_a_hard_failure(tmp_path: Path):
    """A marker that exists but lost its day file is corruption, not progress."""
    _range_dir(tmp_path, "stk_ohlcv", "tushare", "20241201_20241204")
    cache = _cache_marker(tmp_path, "stk_ohlcv", "tushare", "20241201_20241204", "20241204")
    (cache / "20241204.parquet").unlink()

    _, stats = _enumerate(tmp_path)

    assert stats["unusable"] == ["tushare/20241201_20241204"]
    assert stats["unsliced"] == []
