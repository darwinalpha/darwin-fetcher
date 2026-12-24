"""Tests for the darwin-handler-backed loop expansion integration."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest
from darwin_handler import UnknownHandlerError

from darwin_fetcher import config, loops

ROOT = Path(__file__).resolve().parents[2]


def _frame(rows):
    return pd.DataFrame(rows, columns=["symbol", "exchange"])


def _capture(params, ctx):
    """External handler used to test ``module:function`` references."""
    return [f"{ctx['region']}:{ctx['stage']}:{ctx['hook']}:{params['auto'].region}"]


def test_registry_covers_every_configured_loop_name():
    config.load_config()
    names = set()
    for path in (ROOT / "src/darwin_fetcher/config/adapters").glob("*.json"):
        names.update(re.findall(r'"loop":\s*"([^"]+)"', path.read_text(encoding="utf-8")))
    assert names
    for name in names:
        assert loops.LOOP_REGISTRY.find(name).fn is not None
    assert {"loop_symbols_from_stock_code_no_bj", "loop_index_code", "loop_symbols_from_etf_code"} <= names


def test_no_bj_filters_suffix_and_exchange_on_frame():
    frame = _frame([
        ("600000.SH", "SH"),
        ("000001.SZ", "SZ"),
        ("830001.BJ", "BJ"),
        ("920002.BJ", "SH"),  # suffix wins
        ("430003.NQ", "BJ"),  # exchange wins
    ])
    result = loops.loop_symbols_from_stock_code_no_bj(
        {"auto": type("Auto", (), {"frame": lambda self: frame})()}, {}
    )
    assert result["symbol"].tolist() == ["600000.SH", "000001.SZ"]


def test_empty_loop_dispatches_auto_handler(monkeypatch):
    frame = _frame([("600000.SH", "SH")])
    calls = []

    def fake_frame(region, symbol_type):
        calls.append((region, symbol_type))
        return frame

    monkeypatch.setattr(loops, "_region_frame", fake_frame)
    assert loops.resolve_symbols("", "cn") == ["600000.SH"]
    assert loops.resolve_symbols("loop_symbols_from_stock_code", "cn") == ["600000.SH"]
    assert calls == [("cn", "stock"), ("cn", "stock")]


def test_handler_receives_auto_and_context(monkeypatch):
    seen = {}

    def fake_dispatch(ref, params, ctx, *, registry=None):
        seen.update(ref=ref, params=params, ctx=ctx, registry=registry)
        return ["600000.SH"]

    monkeypatch.setattr(loops, "dispatch", fake_dispatch)
    assert loops.resolve_symbols("loop_symbols_from_stock_code_no_bj", "cn") == ["600000.SH"]
    assert seen["ref"] == "loop_symbols_from_stock_code_no_bj"
    assert isinstance(seen["params"]["auto"], loops.AutoSymbols)
    assert seen["ctx"] == {"stage": "fetch", "hook": "fetch.loop", "region": "cn"}
    assert seen["registry"] is loops.LOOP_REGISTRY


def test_unknown_loop_fails_before_reading_symbols(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("symbol data must not be read for an unknown handler")

    monkeypatch.setattr(loops, "_region_frame", explode)
    with pytest.raises(UnknownHandlerError):
        loops.resolve_symbols("loop_missing", "cn")


def test_full_handler_id_and_external_import_reference(monkeypatch):
    monkeypatch.setattr(
        loops,
        "_region_frame",
        lambda region, symbol_type: _frame([("600000.SH", "SH"), ("830001.BJ", "BJ")]),
    )
    assert loops.resolve_symbols("darwin_fetcher.loops::loop_symbols_from_stock_code_no_bj", "cn") == ["600000.SH"]
    assert loops.resolve_symbols("tests.unit.test_loops:_capture", "cn") == [
        "cn:fetch:fetch.loop:cn"
    ]


def test_universe_handlers_query_their_own_type_without_loading_auto(monkeypatch):
    calls = []

    def fake_frame(region, symbol_type):
        calls.append((region, symbol_type))
        return _frame([(f"{region}.{symbol_type}", "XX")])

    monkeypatch.setattr(loops, "_region_frame", fake_frame)
    assert loops.resolve_symbols("loop_index_code", "us") == ["us.index"]
    assert loops.resolve_symbols("loop_global_index_code", "cn") == ["global.index"]
    assert loops.resolve_symbols("loop_symbols_from_etf_code", "hk") == ["hk.etf"]
    assert calls == [("us", "index"), ("global", "index"), ("hk", "etf")]


def test_list_output_is_normalized_to_strings(monkeypatch):
    monkeypatch.setattr(loops, "dispatch", lambda *a, **kw: ["600000.SH", 1])
    assert loops.resolve_symbols("loop_symbols_from_stock_code", "cn") == ["600000.SH", "1"]


def test_strip_region_suffix_is_generic_and_does_not_mutate_cache(monkeypatch):
    frames = {
        ("us", "stock"): _frame([("A.US", "US"), ("AA.US", "US"), ("BRK.B.US", "US")]),
        ("hk", "stock"): _frame([("00001.HK", "HK"), ("09988.HK", "HK")]),
        ("cn", "stock"): _frame([("600000.SH", "SH"), ("000001.SZ", "SZ")]),
    }
    monkeypatch.setattr(loops, "_region_frame", lambda region, symbol_type: frames[(region, symbol_type)])
    assert loops.resolve_symbols("loop_strip_region_suffix", "us") == ["A", "AA", "BRK.B"]
    assert loops.resolve_symbols("loop_strip_region_suffix", "hk") == ["00001", "09988"]
    assert loops.resolve_symbols("loop_strip_region_suffix", "cn") == ["600000.SH", "000001.SZ"]
    assert loops.resolve_symbols("loop_strip_region_suffix", "us", strip_suffix=".US") == ["A", "AA", "BRK.B"]
    # Cached frames are shared across handlers; stripping must not mutate them.
    assert frames[("us", "stock")]["symbol"].tolist() == ["A.US", "AA.US", "BRK.B.US"]


def test_us_adapter_types_pair_strip_loop_with_clean_suffix():
    config.load_config()
    for source in ("finzdata", "massive", "yfinance"):
        for ftype in config.list_types(source):
            cfg = config.type_config(source, ftype)
            if not cfg.get("enabled", True):
                continue
            if ftype == "gold_us_hist":
                assert cfg.get("loop") == ""
                assert config.clean_symbol_suffix(source, ftype) == ""
            else:
                assert cfg.get("loop") == "loop_strip_region_suffix", (source, ftype)
                assert config.clean_symbol_suffix(source, ftype) == ".US", (source, ftype)


def test_hist_types_without_symbol_dimension_do_not_inherit_stock_loop():
    config.load_config()
    for source, ftype in (
        ("tushare", "gold_hist"),
        ("tushare", "stock_market_hist"),
        ("zzshare", "stock_sentiment_hist"),
    ):
        cfg = config.type_config(source, ftype)
        assert cfg.get("loop") == ""
        assert cfg.get("item_arg") == ""
        blob = str(cfg.get("kwargs")) + str(cfg.get("cli_args")) + str(cfg.get("filename"))
        assert "{symbol}" not in blob, (source, ftype)
    # index_dailybasic requires trade_date or ts_code: it must loop real index codes.
    assert config.type_config("tushare", "stock_index_basic_hist")["loop"] == "loop_index_code"
