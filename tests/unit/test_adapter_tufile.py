"""Offline behavior locks for the local-file (tufile) adapter."""

from __future__ import annotations

import os
import subprocess
import tarfile
from pathlib import Path

import pandas as pd
import pytest

from darwin_collector import AdapterDataError
from darwin_fetcher import config
from darwin_fetcher.adapters.tufile import TufileAdapter
from darwin_fetcher.request import build_request

ROOT = Path(__file__).resolve().parents[2]
_root_str = str(ROOT)
ROOT_POSIX = "/" + _root_str[0].lower() + _root_str.split(":", 1)[1].replace("\\", "/")
PY = ROOT / ".venv" / "Scripts" / "python.exe"
ARCHIVE = "daily/daily.tar.gz"
MEMBER = "daily/data/daily__trade_date=20000104.parquet"
OTHER = "daily/data/daily__trade_date=20000105.parquet"


def _frame(date: str) -> pd.DataFrame:
    return pd.DataFrame({"trade_date": [date], "close": [10.5]})


def _make_archive(tmp_path: Path) -> None:
    data_dir = tmp_path / "daily" / "data"
    data_dir.mkdir(parents=True)
    _frame("20000104").to_parquet(data_dir / Path(MEMBER).name, index=False)
    _frame("20000105").to_parquet(data_dir / Path(OTHER).name, index=False)
    archive = tmp_path / ARCHIVE
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tf:
        for name in (MEMBER, OTHER):
            tf.add(data_dir / Path(name).name, arcname=name)


def test_reads_only_requested_member_from_tar(tmp_path):
    _make_archive(tmp_path)
    adapter = TufileAdapter()
    adapter.ensure_ready({"base_dir": str(tmp_path)})
    frame = adapter.collect_once("parquet_in_tar", archive=ARCHIVE, member=MEMBER)
    assert frame["trade_date"].tolist() == ["20000104"]
    assert frame["close"].tolist() == [10.5]
    adapter.close()


def test_missing_member_raises_data_error(tmp_path):
    _make_archive(tmp_path)
    adapter = TufileAdapter()
    adapter.ensure_ready({"base_dir": str(tmp_path)})
    with pytest.raises(AdapterDataError):
        adapter.collect_once(
            "parquet_in_tar", archive=ARCHIVE, member="daily/data/nope.parquet"
        )
    adapter.close()


def test_member_path_traversal_rejected(tmp_path):
    _make_archive(tmp_path)
    adapter = TufileAdapter()
    adapter.ensure_ready({"base_dir": str(tmp_path)})
    with pytest.raises(AdapterDataError):
        adapter.collect_once(
            "parquet_in_tar", archive=ARCHIVE, member="../outside.parquet"
        )
    adapter.close()


def test_missing_base_dir_raises_data_error():
    adapter = TufileAdapter()
    with pytest.raises(AdapterDataError):
        adapter.ensure_ready({})


def test_api_alias_maps_to_request_method(monkeypatch):
    cfg = {"api": "parquet_in_tar", "kwargs": {"archive": "x"}}
    monkeypatch.setattr(config, "type_config", lambda source, ftype: cfg)
    request = build_request(
        source="tufile", type_config=cfg, cli_args={}, fetch_type="stock_daily"
    )
    assert request.method == "parquet_in_tar"


def test_source_enabled_is_declared_at_source_level():
    config.load_config()
    assert config.source_enabled("tufile") is False
    assert config.source_enabled("tushare") is True


def test_stock_adj_daily_is_configured():
    config.load_config()
    cfg = config.type_config("tufile", "stock_adj_daily")
    assert cfg["api"] == "parquet_in_tar"
    assert cfg["kwargs"]["archive"] == "adj_factor/adj_factor.tar.gz"
    assert cfg["kwargs"]["member"] == "adj_factor/data/adj_factor__trade_date={date_c}.parquet"


def test_tufile_clean_map_matches_tushare():
    config.load_config()
    assert config.clean_map_for("tufile", "stock_daily") == ["stk_ohlcv"]
    assert config.clean_map_for("tufile", "stock_adj_daily") == ["stk_adj"]
    rules = config.clean_field_rules("tufile", "stock_daily")
    assert rules["mapping"]["ts_code"] == "symbol"
    assert rules["transform"]["volume"] == {"factor": 100}


def test_all_tufile_types_are_configured():
    config.load_config()
    types = config.list_types("tufile")
    assert len(types) == 185
    for name in types:
        cfg = config.type_config("tufile", name)
        assert cfg.get("api") == "parquet_in_tar", name
        assert cfg["kwargs"]["archive"].endswith(".tar.gz"), name
        assert "{date_c}" in cfg["kwargs"]["member"] or "{symbol}" in cfg["kwargs"]["member"] or "parquet" in cfg["kwargs"]["member"], name


def test_full_type_names_follow_conventions():
    config.load_config()
    expected = {
        "daily": "stock_daily",
        "adj_factor": "stock_adj_daily",
        "daily_basic": "stock_fundamentals_daily",
        "income": "stock_finance_income_hist",
        "fund_nav": "fund_nav",
        "hk_daily": "stock_hk_daily",
        "us_daily_adj": "stock_us_daily_adj",
        "fut_daily": "futures_daily",
    }
    for api, type_name in expected.items():
        cfg = config.type_config("tufile", type_name)
        assert cfg, api
        assert cfg["kwargs"]["archive"] == f"{api}/{api}.tar.gz"


def test_range_and_key_types_have_disjoint_loops():
    config.load_config()
    range_cfg = config.type_config("tufile", "stock_fx_daily")
    assert range_cfg["cli_args"] == ["start_date", "end_date"]
    assert range_cfg.get("loop", "") == ""
    assert "{start_date_c}" in range_cfg["kwargs"]["member"]

    key_cfg = config.type_config("tufile", "fund_nav")
    assert key_cfg["cli_args"] == ["symbol"]
    assert key_cfg["loop"] == "loop_tufile_keys"
    assert "{symbol}" in key_cfg["kwargs"]["member"]


def test_keyed_types_use_constant_date_key():
    """Keyed shards use a fixed, date-shaped path_dir; no /keys token."""
    config.load_config()
    for name in ("fund_nav", "fund_adj", "stock_index_weight"):
        cfg = config.type_config("tufile", name)
        assert cfg["path_dir"] == "{source}/{type}/20260101", name
        assert cfg["filename"] == "{symbol}", name


def test_no_keyed_type_uses_old_keys_dir():
    config.load_config()
    for name in config.list_types("tufile"):
        cfg = config.type_config("tufile", name) or {}
        assert cfg.get("path_dir") != "{source}/{type}/keys", name


def _print_tasks(*extra: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["DARWIN_FETCHER_PYTHON"] = str(PY)
    return subprocess.run(
        [
            "bash",
            "scripts/fetch_batch.sh",
            "--types",
            "stock_daily",
            "--date",
            "2000-01-04",
            "--print-tasks",
            "--root",
            ROOT_POSIX,
            *extra,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def test_explicit_source_activates_disabled_source():
    explicit = _print_tasks("--source", "tufile")
    assert explicit.returncode == 0, explicit.stderr
    assert any(line.startswith("tufile|") for line in explicit.stdout.splitlines())

    implicit = _print_tasks()
    assert implicit.returncode == 0, implicit.stderr
    assert not any(line.startswith("tufile|") for line in implicit.stdout.splitlines())
