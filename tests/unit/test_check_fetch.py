"""check_fetch: read-only done/raw consistency report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.utils.check_fetch import check  # type: ignore[import-not-found]


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _done(root: Path, name: str, data_rel: str, manifest_rel: str, rows: int = 1) -> None:
    base = root / "data/done/fetch/baostock/stock_daily/20261127"
    _write(base / name, {"data_path": data_rel, "manifest_path": manifest_rel})
    _write(root / manifest_rel, {"rows": rows, "params": {"attempts": 2}})


def test_clean_tree_reports_no_mismatch(tmp_path: Path):
    root_rel = "data/raw/baostock/stock_daily/20261127/20261127.parquet"
    man_rel = "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
    _done(tmp_path, "done.20261127.json", root_rel, man_rel)
    (tmp_path / root_rel).write_bytes(b"parquet")

    rows = check(tmp_path, "", "", 0, 0)
    assert len(rows) == 1
    assert rows[0]["records"]["done."] == 1
    assert rows[0]["done_no_raw"] == rows[0]["raw_no_done"] == 0
    assert rows[0]["attempts"] == {2: 1}


def test_missing_raw_and_orphan_raw_are_reported(tmp_path: Path):
    _done(tmp_path, "done.A.json", "data/raw/baostock/stock_daily/20261127/A.parquet",
          "data/raw/baostock/stock_daily/20261127/A.parquet.meta.json")
    orphan = tmp_path / "data/raw/baostock/stock_daily/20261127/B.parquet"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"parquet")

    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["done_no_raw"] == 1
    assert rows[0]["raw_no_done"] == 1
    assert rows[0]["examples"]["raw_no_done"][0].endswith("B.parquet")


def test_empty_with_raw_and_suspicious_empty(tmp_path: Path):
    rel = "data/raw/baostock/stock_daily/20261127/C.parquet"
    man = "data/raw/baostock/stock_daily/20261127/C.parquet.meta.json"
    _done(tmp_path, "empty.C.json", rel, man, rows=0)
    (tmp_path / rel).write_bytes(b"parquet")

    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["records"]["empty."] == 1
    assert rows[0]["empty_with_raw"] == 1
    assert rows[0]["suspicious_empty"] == 1


def test_incomplete_group_does_not_count_toward_expect(tmp_path: Path):
    base = tmp_path / "data/done/fetch/baostock/stock_hist"
    _write(base / ".expect", {"symbols": {"expected": 300}})
    (base / "20241204_20241204").mkdir(parents=True, exist_ok=True)
    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["expect_expected"] is None
    assert rows[0]["incomplete_groups"] == 1

    (base / "20241204_20241204" / "_complete.json").write_text("{}", encoding="utf-8")
    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["expect_expected"] == 300
    assert rows[0]["incomplete_groups"] == 0


def test_incomplete_group_does_not_count_toward_expect(tmp_path: Path):
    base = tmp_path / "data/done/fetch/baostock/stock_hist"
    _write(base / ".expect", {"symbols": {"expected": 300}})
    (base / "20241204_20241204").mkdir(parents=True, exist_ok=True)
    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["expect_expected"] is None
    assert rows[0]["incomplete_groups"] == 1

    (base / "20241204_20241204" / "_complete.json").write_text("{}", encoding="utf-8")
    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["expect_expected"] == 300
    assert rows[0]["incomplete_groups"] == 0
