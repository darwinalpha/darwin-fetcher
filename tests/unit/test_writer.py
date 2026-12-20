#tests/unit/test_writer.py
"""Unit tests for the atomic parquet + manifest writer."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timezone

import pandas as pd

from darwin_fetcher.constants import SCHEMA_VERSION
from darwin_fetcher.writer import Writer


def test_write_parquet_and_manifest(tmp_path):
    frame = pd.DataFrame([{"date": "2026-11-27", "code": "sh.600000", "close": 10.5}])
    writer = Writer(tmp_path)
    data_path = tmp_path / "data" / "stock_daily.parquet"
    result = writer.write(frame, data_path=data_path)

    assert result.data_path == data_path
    assert result.rows == 1
    assert result.columns == ["date", "code", "close"]
    assert data_path.is_file()

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert manifest["status"] == "success"
    assert manifest["exit_code"] == 0
    assert manifest["rows"] == 1
    # The manifest is path-free: it sits beside the parquet and derives the
    # data file name from its own name. Moving the pair needs no rewrite.
    assert "data_path" not in manifest
    assert manifest["params"] == {}
    assert manifest["data_hash"].startswith("sha256:")


def test_write_promotes_datetime_index(tmp_path):
    frame = pd.DataFrame(
        {"close": [10.0, 11.0]},
        index=pd.to_datetime(["2026-11-26", "2026-11-27"]),
    )
    frame.index.name = "Date"
    writer = Writer(tmp_path)
    result = writer.write(frame, data_path=tmp_path / "hist.parquet")

    assert "Date" in result.columns
    back = pd.read_parquet(tmp_path / "hist.parquet")
    assert list(back.columns) == ["Date", "close"]


def test_write_default_range_index_unchanged(tmp_path):
    frame = pd.DataFrame({"a": [1, 2]})
    writer = Writer(tmp_path)
    result = writer.write(frame, data_path=tmp_path / "flat.parquet")
    assert result.columns == ["a"]


def test_write_stringifies_non_string_columns(tmp_path):
    frame = pd.DataFrame(
        [[1.0, 2.0]],
        columns=pd.to_datetime(["2025-09-28", "2024-09-29"]),
    )
    writer = Writer(tmp_path)
    result = writer.write(frame, data_path=tmp_path / "financials.parquet")

    assert all(isinstance(c, str) for c in result.columns)
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert all(isinstance(c, str) for c in manifest["columns"])


def test_write_empty_frame(tmp_path):
    writer = Writer(tmp_path)
    result = writer.write(pd.DataFrame(), data_path=tmp_path / "empty.parquet")
    assert result.empty is True
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "empty"


def test_dry_run_skips_disk(tmp_path):
    writer = Writer(tmp_path)
    result = writer.write(
        pd.DataFrame([{"a": 1}]), data_path=tmp_path / "dry-run.parquet", dry_run=True
    )
    assert result.data_path is None
    assert not (tmp_path / "fake.parquet").exists()


def test_write_records_fetch_params_only(tmp_path):
    writer = Writer(tmp_path)
    result = writer.write(
        pd.DataFrame([{"a": 1}]),
        data_path=tmp_path / "params.parquet",
        params={"source": "tushare", "type": "stock_daily", "date": "2026-11-27"},
    )
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["params"] == {
        "source": "tushare", "type": "stock_daily", "date": "2026-11-27",
    }
    assert "root" not in manifest["params"]
    assert "cmd" not in manifest


def test_manifest_constructor_takes_no_path(tmp_path):
    writer = Writer(tmp_path)
    names = inspect.signature(writer.manifest).parameters
    assert not any("path" in name.lower() for name in names)
    payload = writer.manifest(
        status="success",
        exit_code=0,
        rows=1,
        columns=["a"],
        started_at=datetime.now(timezone.utc),
        data_hash="sha256:deadbeef",
        data_size_bytes=7,
    )
    assert payload["data_hash"] == "sha256:deadbeef"
    assert payload["data_size_bytes"] == 7


def _load_config():
    from darwin_fetcher import config
    config.load_config()


def test_manifest_has_full_stamp_contract(tmp_path):
    """source/type drive the exchange zone; all six stamp fields are written."""
    from datetime import timedelta
    _load_config()
    writer = Writer(tmp_path)
    # baostock/etf_daily has no explicit exchange -> app default Asia/Shanghai.
    fixed = writer.manifest(
        status="success", exit_code=0, rows=1, columns=["a"],
        started_at=datetime(2026, 12, 19, 22, 0, 0, tzinfo=timezone.utc),
        source="baostock", fetch_type="etf_daily",
    )
    assert fixed["timezone"] == "Asia/Shanghai"
    assert fixed["started_at"].startswith("2026-12-20T06:00:00+08:00")
    assert fixed["finished_at"].endswith("+08:00")
    assert fixed["started_at_utc"] == "2026-12-19T22:00:00Z"
    assert fixed["finished_at_utc"].endswith("Z")

    near_now = writer.manifest(
        status="success", exit_code=0, rows=1, columns=["a"],
        started_at=datetime.now(timezone.utc) - timedelta(seconds=2),
        source="baostock", fetch_type="etf_daily",
    )
    assert 0 <= near_now["duration_seconds"] < 5


def test_manifest_us_exchange_and_fallback_zone(tmp_path):
    """An explicit US exchange yields -05:00; no source falls back to app zone."""
    _load_config()
    writer = Writer(tmp_path)
    us = writer.manifest(
        status="success", exit_code=0, rows=1, columns=["a"],
        started_at=datetime(2026, 12, 19, 22, 0, 0, tzinfo=timezone.utc),
        source="yfinance", fetch_type="stock_us_daily",
    )
    assert us["timezone"] == "America/New_York"
    assert us["started_at"].endswith("-05:00")

    # No source/type -> app default zone (never a bare UTC offset).
    plain = writer.manifest(
        status="success", exit_code=0, rows=1, columns=["a"],
        started_at=datetime(2026, 12, 19, 22, 0, 0, tzinfo=timezone.utc),
    )
    assert plain["timezone"] == "Asia/Shanghai"
    assert plain["started_at_utc"] == "2026-12-19T22:00:00Z"


def test_write_localizes_manifest_on_disk(tmp_path):
    """The full stamp contract reaches the sidecar written by write()."""
    _load_config()
    writer = Writer(tmp_path)
    result = writer.write(
        pd.DataFrame({"a": [1]}),
        data_path=tmp_path / "x.parquet",
        started_at=datetime(2026, 12, 19, 22, 0, 0, tzinfo=timezone.utc),
        source="baostock", fetch_type="etf_daily",
    )
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["timezone"] == "Asia/Shanghai"
    assert "+08:00" in manifest["started_at"]
    assert "+08:00" in manifest["finished_at"]
    assert manifest["started_at_utc"].endswith("Z")
    assert "duration_seconds" in manifest


def test_write_manifest_only(tmp_path):
    writer = Writer(tmp_path)
    path = tmp_path / "fail.meta.json"
    writer.write_manifest_only(
        manifest_path=path,
        status="failed",
        exit_code=3,
        started_at=datetime.now(timezone.utc),
        params={"source": "tushare", "type": "stock_daily"},
        error="network down",
    )
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["status"] == "failed"
    assert manifest["exit_code"] == 3
    assert manifest["error"] == "network down"
    assert manifest["params"] == {"source": "tushare", "type": "stock_daily"}
    assert manifest["data_hash"] == ""
    assert manifest["data_size_bytes"] == 0


def test_write_parquet_atomic_creates_parent_and_replaces(tmp_path):
    """The shared helper is what writer.write and selector both use.

    It must create the parent chain, leave no ``*.tmp*`` sibling behind, and
    overwrite an existing file (selector rewrites a unit in place).
    """
    from darwin_fetcher.writer import write_parquet_atomic

    path = tmp_path / "clean" / "stk_daily" / "20261204.parquet"
    write_parquet_atomic(pd.DataFrame({"a": [1, 2]}), path)
    assert path.is_file()
    assert pd.read_parquet(path)["a"].tolist() == [1, 2]
    assert list(path.parent.glob("*.tmp*")) == []

    write_parquet_atomic(pd.DataFrame({"a": [3]}), path)
    assert pd.read_parquet(path)["a"].tolist() == [3]
    assert list(path.parent.glob("*.tmp*")) == []


def test_write_parquet_atomic_csv_sidecar(tmp_path):
    from darwin_fetcher.writer import write_parquet_atomic

    path = tmp_path / "unit.parquet"
    write_parquet_atomic(pd.DataFrame({"a": [1]}), path, csv=True)
    assert path.with_suffix(".csv").is_file()
    assert path.with_suffix(".csv").read_text(encoding="utf-8").strip() == "a\n1"


def test_write_parquet_atomic_no_mkdir_fails_on_missing_parent(tmp_path):
    """A caller that owns the directory can ask the helper not to create it."""
    import pytest

    from darwin_fetcher.writer import write_parquet_atomic

    path = tmp_path / "missing" / "unit.parquet"
    with pytest.raises(OSError):
        write_parquet_atomic(pd.DataFrame({"a": [1]}), path, mkdir=False)
