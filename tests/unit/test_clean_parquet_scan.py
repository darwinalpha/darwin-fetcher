"""Unit tests for scripts/utils/clean_parquet_scan.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from darwin_fetcher import config


def _load_scan_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "utils" / "clean_parquet_scan.py"
    spec = importlib.util.spec_from_file_location("clean_parquet_scan", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["clean_parquet_scan"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_scan_clean_parquets_uses_contract_exchange_for_range_dir(tmp_path: Path, monkeypatch):
    mod = _load_scan_module()

    # 2026-04-06 is Easter Monday: NYSE is open, SSE/HKEX are closed.
    range_dir = tmp_path / "stk_ohlcv_us" / "yfinance" / "20260403_20260407"
    range_dir.mkdir(parents=True)
    (range_dir / "AAPL.parquet").write_bytes(b"stub")

    monkeypatch.setattr(
        config,
        "clean_type_config",
        lambda ct: {"exchange": "NYSE"} if ct == "stk_ohlcv_us" else {},
    )

    rows = mod.scan_clean_parquets(tmp_path, clean_type_filter="stk_ohlcv_us")
    dates = {d for d, ct, _ in rows if ct == "stk_ohlcv_us"}
    assert "20260406" in dates
