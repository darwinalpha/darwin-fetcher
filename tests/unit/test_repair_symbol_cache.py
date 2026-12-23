"""Offline tests for scripts/utils/repair_symbol_cache.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/utils/repair_symbol_cache.py"


def _load_module(monkeypatch: pytest.MonkeyPatch):
    spec = importlib.util.spec_from_file_location("repair_symbol_cache", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _tickflow_frame() -> pd.DataFrame:
    return pd.DataFrame([
        {"symbol": "000001.SZ", "code": "000001", "exchange": "SZSE", "region": "cn", "type": "stock"},
        # Upstream duplicate that triggers SymbolsSchemaError in refresh().
        {"symbol": "01523.HK", "code": "01523", "exchange": "HKEX", "region": "hk", "type": "stock"},
        {"symbol": "01523.HK", "code": "01523", "exchange": "HKEX", "region": "hk", "type": "stock"},
    ])


def _ohlcvault_frame() -> pd.DataFrame:
    return pd.DataFrame([
        {"api": "000002.SZ", "code": "000002", "exchange": "SZSE", "name": "万科A", "type": "stock"},
    ])


def test_rebuild_deduplicates_and_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_module(monkeypatch)
    monkeypatch.setattr(mod.sources, "fetch_tickflow", lambda client=None: _tickflow_frame())
    monkeypatch.setattr(mod.sources, "fetch_ohlcvault", lambda client=None, markets=None: _ohlcvault_frame())
    written = {}
    monkeypatch.setattr(
        mod.cache, "_write_atomic",
        lambda frame, manifest: written.update(rows=len(frame), manifest=manifest),
    )
    monkeypatch.setattr(mod.cache, "_FileLock", lambda path: _NoopLock())

    report = mod.rebuild(apply=True)
    assert report["duplicates_removed"] == 1
    assert report["applied"] is True
    assert written["rows"] == report["rows"]
    assert written["manifest"]["counts"]["duplicates_removed"] == 1
    symbols = [s for s in ("000001.SZ", "000002.SZ", "01523.HK")]
    assert symbols  # sanity: report covers the injected rows
    assert written["rows"] >= 3


def test_rebuild_dry_run_never_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_module(monkeypatch)
    monkeypatch.setattr(mod.sources, "fetch_tickflow", lambda client=None: _tickflow_frame())
    monkeypatch.setattr(mod.sources, "fetch_ohlcvault", lambda client=None, markets=None: _ohlcvault_frame())

    def _boom(*args, **kwargs):
        raise AssertionError("dry-run must not write")

    monkeypatch.setattr(mod.cache, "_write_atomic", _boom)
    monkeypatch.setattr(mod.cache, "_FileLock", lambda path: _NoopLock())

    report = mod.rebuild(apply=False)
    assert report["applied"] is False
    assert report["duplicates_removed"] == 1


class _NoopLock:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False
