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
