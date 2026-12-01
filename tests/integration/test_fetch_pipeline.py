"""Integration tests for the full fetch pipeline using an offline adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from darwin_fetcher import fetcher as fetcher_module
from darwin_fetcher.constants import EXIT_EXISTS, EXIT_OK, EXIT_SKIP


@pytest.fixture
def offline_manager(monkeypatch):
    """Register a fake adapter that performs no network I/O."""
    from tests.fakes.fake_adapter import FakeAdapter

    captured = {}

    def fake_register(manager):
        adapter = FakeAdapter()
        manager.register("baostock", lambda: adapter)
        captured["adapter"] = adapter

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    return captured


def _args(root: Path, **overrides):
    args = {
        "source": "baostock",
        "type": "stock_daily",
        "date": "2026-11-27",
        "root": str(root),
        "overwrite": False,
        "dry-run": False,
        "csv": False,
        "outfile": None,
        "manifest": None,
        "list-types": False,
    }
    args.update(overrides)
    return args


def test_full_pipeline_writes_data_and_manifest(tmp_path, offline_manager):
    exit_code = fetcher_module.run_fetch(_args(tmp_path))
    assert exit_code == EXIT_OK

    data = tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet"
    manifest_path = data.with_name("20261127.parquet.meta.json")
    assert data.is_file()
    assert manifest_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert manifest["rows"] == 1
    assert manifest["schema_version"] == "1"

    method, kwargs = offline_manager["adapter"].calls[0]
    assert method == "query_daily_history_k_AStock"
    assert kwargs == {"date": "2026-11-27"}


def test_existing_file_returns_exit_6(tmp_path, offline_manager):
    fetcher_module.run_fetch(_args(tmp_path))
    exit_code = fetcher_module.run_fetch(_args(tmp_path))
    assert exit_code == EXIT_EXISTS


def test_overwrite_existing_file(tmp_path, offline_manager):
    fetcher_module.run_fetch(_args(tmp_path))
    exit_code = fetcher_module.run_fetch(_args(tmp_path, overwrite=True))
    assert exit_code == EXIT_OK


def test_unsupported_source(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, source="unknown")) == 7


def test_unsupported_type(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, type="unknown")) == 7


def test_dry_run_does_not_write(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, **{"dry-run": True})) == EXIT_OK
    assert not (tmp_path / "data").exists()


def test_hist_pipeline_renders_range_path(tmp_path, offline_manager):
    args = _args(
        tmp_path,
        type="stock_hist",
        date=None,
        symbol="600000.SH",
        **{"start-date": "2026-01-01", "end-date": "2026-01-31"},
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK

    data = tmp_path / "data/raw/baostock/stock_hist/20260101_20260131/600000.SH.parquet"
    assert data.is_file()
    method, kwargs = offline_manager["adapter"].calls[0]
    assert method == "query_history_k_data_plus"
    assert kwargs["code"] == "600000.SH"
    assert kwargs["start_date"] == "2026-01-01"
    assert kwargs["end_date"] == "2026-01-31"


def test_mindate_gate_uses_end_date(tmp_path, offline_manager):
    # Single-date type: end_date is derived from date, then compared to mindate.
    args = _args(
        tmp_path,
        type="etf_daily",
        date="2026-01-01",
    )
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    assert not offline_manager["adapter"].calls


def test_mindate_gate_hist_uses_end_date(tmp_path, offline_manager):
    # Range type: only end_date decides; a low start_date must not trigger skip.
    args = _args(
        tmp_path,
        type="stock_index_hist",
        date=None,
        symbol="000001.SH",
        **{"start-date": "2000-01-01", "end-date": "2004-12-31"},
    )
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    assert not offline_manager["adapter"].calls


def test_single_path_has_no_year_level(tmp_path, offline_manager):
    args = _args(
        tmp_path,
        type="stock_index_single",
        date="2026-11-27",
        symbol="000001.SH",
    )
    assert fetcher_module.run_fetch(args) == EXIT_OK
    data = tmp_path / "data/raw/baostock/stock_index_single/20261127/000001.SH.parquet"
    assert data.is_file()


def test_success_writes_done_checkpoint(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_OK
    checkpoint = (
        tmp_path / "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"
    )
    assert checkpoint.is_file()
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert payload["stage"] == "fetch"
    assert payload["exit_code"] == EXIT_OK
    assert payload["rows"] == 1
    # Minimal process record: references the manifest by path, no field merge.
    assert payload["manifest"] == (
        "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
    )
    assert "data_hash" not in payload
    assert payload["started_at"] and payload["finished_at"]


def test_processed_checkpoint_short_circuits(tmp_path, monkeypatch):
    # Shared call log across adapter instances: run_fetch builds a fresh
    # manager per run, so instance-level calls cannot prove "no collect".
    calls: list[str] = []

    def shared_register(manager):
        from tests.fakes.fake_adapter import FakeAdapter

        adapter = FakeAdapter()
        original = adapter.collect_once

        def recording(method, **kwargs):
            calls.append(method)
            return original(method, **kwargs)

        adapter.collect_once = recording
        manager.register("baostock", lambda: adapter)

    monkeypatch.setattr(fetcher_module, "_register_adapters", shared_register)
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_OK
    assert len(calls) == 1
    assert fetcher_module.run_fetch(_args(tmp_path)) == EXIT_EXISTS
    # The second run stopped at the checkpoint: no collect, no manifest rewrite.
    assert len(calls) == 1
    manifest = json.loads(
        (tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json")
        .read_text(encoding="utf-8")
    )
    assert manifest["status"] == "success"


def test_overwrite_resets_checkpoint(tmp_path, offline_manager):
    fetcher_module.run_fetch(_args(tmp_path))
    done_dir = tmp_path / "data/done/fetch/baostock/stock_daily/20261127"
    assert list(done_dir.glob("done.*.json"))
    assert fetcher_module.run_fetch(_args(tmp_path, overwrite=True)) == EXIT_OK
    # Old record replaced, exactly one variant remains.
    assert [p.name for p in done_dir.glob("*.json")] == ["done.20261127.json"]


def test_empty_frame_writes_empty_checkpoint(tmp_path, monkeypatch):
    import pandas as pd

    from tests.fakes.fake_adapter import FakeAdapter

    # One shared adapter instance: run_fetch builds a fresh manager per run,
    # so the fixture's per-call adapter would discard the swapped frame.
    adapter = FakeAdapter()
    monkeypatch.setattr(
        fetcher_module,
        "_register_adapters",
        lambda manager: manager.register("baostock", lambda: adapter),
    )
    assert fetcher_module.run_fetch(_args(tmp_path, overwrite=True)) == EXIT_OK
    adapter.frame = pd.DataFrame()
    assert fetcher_module.run_fetch(_args(tmp_path, overwrite=True)) == EXIT_OK
    done_dir = tmp_path / "data/done/fetch/baostock/stock_daily/20261127"
    assert list(done_dir.glob("empty.*.json"))
    assert not list(done_dir.glob("done.*.json"))


def test_skip_writes_skip_checkpoint(tmp_path, offline_manager):
    args = _args(tmp_path, type="etf_daily", date="2026-01-01")
    assert fetcher_module.run_fetch(args) == EXIT_SKIP
    checkpoint = tmp_path / "data/done/fetch/baostock/etf_daily/20260101/skip.20260101.json"
    assert checkpoint.is_file()
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert payload["status"] == "skipped"


def test_fail_writes_fail_checkpoint(tmp_path, monkeypatch):
    from darwin_collector.exceptions import AdapterDataError

    def failing_register(manager):
        from tests.fakes.fake_adapter import FakeAdapter

        adapter = FakeAdapter()

        def boom(method, **kwargs):
            raise AdapterDataError("bad payload")

        adapter.collect_once = boom
        manager.register("baostock", lambda: adapter)

    monkeypatch.setattr(fetcher_module, "_register_adapters", failing_register)
    exit_code = fetcher_module.run_fetch(_args(tmp_path))
    assert exit_code == 1
    done_dir = tmp_path / "data/done/fetch/baostock/stock_daily/20261127"
    checkpoint = done_dir / "fail.20261127.json"
    assert checkpoint.is_file()
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert payload["status"] == "failed"


def test_dry_run_writes_no_checkpoint(tmp_path, offline_manager):
    assert fetcher_module.run_fetch(_args(tmp_path, **{"dry-run": True})) == EXIT_OK
    assert not (tmp_path / "data").exists()
