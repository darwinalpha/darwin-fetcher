#tests/unit/test_cleaner.py
"""Unit tests for the clean stage python tier (cleaner.py).

Offline: synthetic fetch done records + raw parquets in tmp_path; the engine
runs in-memory. Exercises the config contract (base merge, mappings), the
exit-code protocol, and the CLEAN_RESULT machine line.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from darwin_fetcher import cleaner, config, middlewares
from darwin_fetcher.constants import (
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SKIP,
)


@pytest.fixture(scope="module", autouse=True)
def _load_config():
    config.load_config()


def _write_raw(root: Path, source: str, fetch_type: str, date_key: str, frame: pd.DataFrame) -> str:
    """Write a raw parquet + sidecar manifest; return the manifest rel path."""
    raw = root / f"data/raw/{source}/{fetch_type}/{date_key}/{date_key}.parquet"
    raw.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(raw, index=False)
    payload = raw.read_bytes()
    digest = "sha256:" + hashlib.sha256(payload).hexdigest()
    manifest_rel = f"data/raw/{source}/{fetch_type}/{date_key}/{date_key}.parquet.meta.json"
    (root / manifest_rel).write_text(
        json.dumps(
            {
                "schema_version": "1",
                "status": "success",
                "rows": len(frame),
                "params": {"source": source, "type": fetch_type},
                "data_hash": digest,
                "run_id": "test",
                "error": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return manifest_rel


def _write_fetch_done(
    root: Path,
    source: str,
    fetch_type: str,
    date_key: str,
    manifest_rel: str,
    *,
    status: str = "success",
    rows: int = 3,
    unit_suffix: str = "2026-11-27",
) -> Path:
    done_dir = root / f"data/done/fetch/{source}/{fetch_type}/{date_key}"
    done_dir.mkdir(parents=True, exist_ok=True)
    path = done_dir / f"done.{date_key}.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "stage": "fetch",
                "unit": f"{source}/{fetch_type}@{unit_suffix}",
                "source": source,
                "type": fetch_type,
                "exit_code": 0,
                "status": status,
                "rows": rows,
                "error": "",
                "started_at": "2026-12-02T00:00:00+00:00",
                "finished_at": "2026-12-02T00:00:01+00:00",
                "manifest_path": manifest_rel,
                "data_hash": "sha256:abc",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


BAOSTOCK_FRAME = pd.DataFrame(
    {
        "code": ["sh.600000", "sz.000001"],
        "date": ["2026-11-27", "2026-11-27"],
        "open": [10.0, 11.5],
        "high": [10.5, 12.0],
        "low": [9.8, 11.2],
        "close": [10.2, 11.8],
        "preclose": [10.0, 11.7],
        "volume": [100000.0, 200000.0],
        "amount": [1020000.0, 2360000.0],
        "turn": [1.5, 2.5],
        "pctChg": [2.0, 0.85],
        "tradestatus": [1, 1],
        "isST": [0, 0],
    }
)


# ftshare serialises OHLC and pct fields as decimal strings (only volume is
# numeric), and reports the change amount rather than the previous close.
FTSHARE_GLOBAL_FRAME = pd.DataFrame(
    {
        "secid": ["100.NDX", "100.NDX", "100.NDX"],
        "code": ["NDX", "NDX", "NDX"],
        "name": ["纳斯达克", "纳斯达克", "纳斯达克"],
        "trade_date": ["2026-12-03", "2026-12-02", "2026-12-01"],
        "open": ["24566.8700", "24681.4700", "24566.4400"],
        "close": ["24773.0200", "24689.0100", "24800.0500"],
        "high": ["24865.4300", "24782.6700", "24841.7800"],
        "low": ["24506.6100", "24551.6800", "24491.3100"],
        "volume": [9976972544, 7560574464, 8401369856],
        "amount": ["0.0000", "0.0000", "0.0000"],
        "amplitude": ["1.4500", "0.9300", "1.4300"],
        "change_pct": ["0.3400", "-0.4500", "1.3100"],
        "change_amount": ["84.0100", "-111.0400", "320.8400"],
        "turnover": ["0.0000", "0.0000", "0.0000"],
    }
)


# ----------------------------------------------------------------- config


def test_build_contract_merges_base():
    c = cleaner.build_contract("stk_ohlcv")
    assert c.name == "stk_ohlcv" and c.enabled
    # 13 output columns in contract order; fields unioned with base (47 total).
    assert len(c.output) == 13
    assert c.output[:2] == ("symbol", "trade_date")
    assert {"symbol", "open", "close", "close_adj"} <= set(c.fields)
    # sort: trade_date desc, then symbol asc.
    assert [(s.field, s.direction) for s in c.sort] == [
        ("trade_date", "descending"),
        ("symbol", "ascending"),
    ]
    # required derivation: keys-less contract -> only sort fields required.
    assert c.is_required("trade_date") and not c.is_required("close")


def test_build_contract_formula_fields():
    c = cleaner.build_contract("stk_ohlcv")
    assert c.fields["close_adj"].formula == "close / (1 + change_pct / 100)"
    assert c.fields["change_pct"].formula == "(close - close_adj) / close_adj * 100"
    assert "high_ge_low" in c.fields["high"].consistency


def test_build_contract_unknown_type():
    with pytest.raises(cleaner.CleanConfigError):
        cleaner.build_contract("no_such_contract")


def test_build_rules_baostock():
    rules = cleaner.build_rules("baostock", "stock_daily")
    assert rules.mapping["code"] == "symbol"
    assert rules.mapping["pctChg"] == "change_pct"
    assert rules.transform["symbol"].action == "symbol_to_standard"
    assert rules.transform["trade_date"].action == "date_to_compact"


def test_build_rules_tushare_factors():
    rules = cleaner.build_rules("tushare", "stock_daily")
    assert rules.mapping["ts_code"] == "symbol"
    assert rules.transform["volume"].kind == "factor"
    assert rules.transform["volume"].factor == 100.0


def test_build_contract_index_ohlcv_global():
    """D26: global indexes get their own contract instead of joining the CN one."""
    c = cleaner.build_contract("stk_index_ohlcv_global")
    assert c.name == "stk_index_ohlcv_global" and c.enabled
    assert c.output == (
        "symbol",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "close_prev",
        "volume",
        "amount",
        "change",
        "change_pct",
        "amplitude",
    )
    # ftshare ships the change amount, not the previous close, so it is derived.
    assert c.fields["close_prev"].formula == "close - change"
    assert [(s.field, s.direction) for s in c.sort] == [
        ("trade_date", "descending"),
        ("symbol", "ascending"),
    ]


def test_build_rules_ftshare_global_index():
    """clean.field is a source-wide default, so the snapshot-oriented entries
    must be neutralised per type: turnover→amount would turn the index's
    turnover rate into its traded value, and the ×100 factor would square up
    percentages that ftshare already reports as percent."""
    rules = cleaner.build_rules("ftshare", "stock_index_global_hist")
    assert rules.mapping["secid"] == "symbol"
    assert rules.mapping["change_amount"] == "change"
    assert rules.mapping["turnover"] == "turnover"  # overrides turnover->amount
    assert rules.transform["change_pct"].action == "to_numeric"
    assert rules.transform["amplitude"].action == "to_numeric"
    assert rules.transform["trade_date"].action == "date_to_compact"
    assert rules.transform["amount"].action == "zero_to_nan"


def test_build_rules_ftshare_eastmoney_flows():
    """Eastmoney flows reuse the ftshare source-level defaults, which were
    written for the snapshot type. Two traps: raw names differ from the
    contract (super_large_*/medium_*), and the source-level factor=100 on
    change_pct hits a string column, which must be neutralised with an action
    rather than left to blow up at transform time."""
    rules = cleaner.build_rules("ftshare", "stock_em_flow_daily")
    assert rules.mapping["code"] == "symbol"
    assert rules.mapping["super_large_net"] == "xlarge_net"
    assert rules.mapping["super_large_pct"] == "xlarge_pct"
    assert rules.mapping["medium_net"] == "mid_net"
    assert rules.mapping["medium_pct"] == "mid_pct"
    assert rules.transform["symbol"].action == "symbol_suffix"
    assert rules.transform["trade_date"].action == "date_to_compact"
    # factor would raise "can't multiply sequence by non-int" on str columns
    assert rules.transform["change_pct"].kind == "action"
    assert rules.transform["change_pct"].action == "to_numeric"

    market = cleaner.build_rules("ftshare", "stock_em_market_flow_daily")
    assert market.transform["market_code"].value == "CN_ALL"
    assert market.transform["market_name"].value == "沪深全市场"


def test_build_rules_ftshare_eastmoney_pools():
    """Boards/members share the pool contracts with zzshare's THS feed, so the
    only thing separating the two sources is the constant `source` column."""
    boards = cleaner.build_rules("ftshare", "stock_em_boards_meta")
    assert boards.mapping["code"] == "pool_code"
    assert boards.mapping["name"] == "pool_name"
    assert boards.transform["source"].value == "EM"
    assert boards.transform["pool_type"].value == "concept"
    assert boards.transform["pool_level"].value == 1

    members = cleaner.build_rules("ftshare", "stock_em_board_members_meta")
    assert members.mapping["board_code"] == "pool_code"
    assert members.mapping["stock_code"] == "symbol"
    assert members.transform["symbol"].action == "symbol_suffix"
    assert members.transform["source"].value == "EM"


def test_em_board_members_filename_is_per_board():
    """One board per unit: a shared filename would make every board overwrite
    the previous one (and the checkpoint would claim it was done)."""
    cfg = config.type_config("ftshare", "stock_em_board_members_meta")
    assert cfg["filename"] == "{board_code}"
    assert "board_code" in cfg["cli_args"]
    cfg = config.type_config("ftshare", "stock_em_boards_meta")
    assert cfg["filename"] == "{type}"  # single snapshot per date


def test_build_rules_ftshare_global_single_merges_hist():
    """The one-day snapshot has the identical row shape, so its rules must be
    the hist rules -- not a hand-copied subset. A copy would drift silently
    the first time the turnover/percentage workarounds are corrected.

    The inheritance is a config-level ``merge`` directive expanded by
    darwin-config at load time, so what we assert here is that load-time
    expansion really reached the rules the cleaner consumes.
    """
    single = cleaner.build_rules("ftshare", "stock_index_global_single")
    hist = cleaner.build_rules("ftshare", "stock_index_global_hist")
    assert dict(single.mapping) == dict(hist.mapping)
    assert set(single.transform) == set(hist.transform)
    for name, spec in hist.transform.items():
        actual = single.transform[name]
        assert (actual.kind, actual.factor, actual.action) == (
            spec.kind,
            spec.factor,
            spec.action,
        ), name


def test_clean_type_merge_is_resolved_before_read():
    """``merge`` must not leak into the runtime tree: the directive is consumed
    by darwin-config, leaving only business keys behind."""
    from darwin_fetcher.config import clean_field_rules
    from darwin_config import get_config

    # Per-source clean mappings now live under cleaner.<source>, not adapter.*.
    assert not get_config("adapter.ftshare.clean")
    raw = get_config("cleaner.ftshare.clean.types.stock_index_global_single")
    assert "merge" not in raw
    assert "extends" not in raw
    # merged content is present statically, with the child's own values winning
    assert raw["mapping"]["turnover"] == "turnover"
    assert raw["outputs"] == ["stk_index_ohlcv_global"]
    assert clean_field_rules("ftshare", "stock_index_global_single")["transform"]


def test_resolve_context_from_fetch_done_record():
    record = {"unit": "20261127", "source": "ftshare", "type": "stock_snapshot"}
    assert cleaner.resolve_context("ftshare", "stock_snapshot", record) == {
        "trade_date": "20261127"
    }
    assert cleaner.resolve_context("ftshare", "etf_hist", {"unit": "510300"}) == {
        "symbol": "510300"
    }
    assert cleaner.resolve_context("ftshare", "stock_hist", {"unit": "000001.SZ"}) == {
        "symbol": "000001.SZ"
    }
    assert cleaner.resolve_context("ftshare", "stock_index_hist", {"unit": "000001.SH"}) == {
        "symbol": "000001.SH"
    }
    assert cleaner.resolve_context("ohlcvault", "stock_hk_hist", {"unit": "00700.HK"}) == {
        "symbol": "00700.HK"
    }
    # Snapshot types carry their run day in the raw parquet path, not in a
    # column or in `unit` (which holds the symbol for loop_symbols types).
    snapshot = {
        "unit": "AAPL",
        "data_path": "data/raw/yfinance/stock_us_info/20261204/AAPL.parquet",
    }
    assert cleaner.resolve_context("yfinance", "stock_us_info", snapshot) == {
        "trade_date": "20261204"
    }
    assert cleaner.resolve_context("yfinance", "stock_us_info", {"unit": "AAPL"}) == {
        "trade_date": None
    }


def test_source_middleware_registered():
    from darwin_fetcher import middlewares as cm

    specs = {s.name for s in cleaner._engine()._registry.resolve()}
    assert {fn.__name__ for fn in cm.SOURCE_MIDDLEWARES} <= specs
    # trade_date is no longer a fake constant transform (middleware owns it)
    assert "trade_date" not in cleaner.build_rules("ftshare", "stock_snapshot").transform


def test_middleware_overrides_are_serializable():
    import json

    # Engine serializes middleware params with default=str; a callable would
    # embed its memory address and break cross-process runs. Values are plain
    # strings from the done record, so JSON stays address-free.
    ov = cleaner.middleware_overrides("ftshare", {"trade_date": "20261127"})
    payload = {name: o.params for name, o in ov.items()}
    blob = json.dumps(payload, sort_keys=True)
    assert "0x" not in blob
    assert "20261127" in blob


def test_source_middleware_fill_columns():
    import pandas as pd
    from darwin_cleaner import CleanContext

    ctx = CleanContext(output_key="stk_ohlcv", contract=None, rules=None, report=None)

    # ftshare filler derives from ts_millis only; unit constants are filled by
    # unit_fill_trade_date, which runs first in SOURCE_MIDDLEWARES.
    df = pd.DataFrame({"ts_millis": [1764489600000]})  # 2025-11-30 16:00 UTC+8
    out = middlewares.ftshare_fill_trade_date(df, ctx, {"source": "ftshare"})
    assert out["trade_date"].tolist() == ["20251130"]

    # existing column wins (the generic unit filler already set it)
    df = pd.DataFrame({"trade_date": ["20261127"], "ts_millis": [1764489600000]})
    assert middlewares.ftshare_fill_trade_date(
        df, ctx, {"source": "ftshare"}
    )["trade_date"].tolist() == ["20261127"]

    df = pd.DataFrame({"close": [1.0]})
    assert middlewares.unit_fill_symbol(
        df, ctx, {"source": "ohlcvault", "symbol": "00700.HK"}
    )["symbol"].tolist() == ["00700.HK"]

    # no unit value declared for this type: the filler is a no-op
    df = pd.DataFrame({"close": [1.0]})
    assert "symbol" not in middlewares.unit_fill_symbol(
        df, ctx, {"source": "ftshare"}
    ).columns

    # snapshot types: generic trade_date filler from the resolved run day
    df = pd.DataFrame({"close": [1.0]})
    assert middlewares.unit_fill_trade_date(
        df, ctx, {"source": "yfinance", "trade_date": "20261204"}
    )["trade_date"].tolist() == ["20261204"]
    df = pd.DataFrame({"trade_date": ["20250101"]})
    assert middlewares.unit_fill_trade_date(
        df, ctx, {"source": "yfinance", "trade_date": "20261204"}
    )["trade_date"].tolist() == ["20250101"]


def test_us_source_mappings():
    """Every configured fetch type maps to a clean contract (2026-12-06)."""
    expected = {
        "massive": {
            "stock_us_daily": ["stk_ohlcv_us"],
            "stock_us_hist": ["stk_ohlcv_us"],
            "stock_us_code_meta": ["stk_us_code_meta"],
        },
        "finzdata": {
            "stock_us_adj_hist": ["stk_ohlcv_us_adj"],
            "stock_us_valuation": ["stk_valuation"],
            "stock_us_profile": ["stk_us_profile"],
            "stock_us_fundamentals": ["stk_us_fundamentals"],
        },
        "yfinance": {
            "stock_us_hist": ["stk_ohlcv_us"],
            "stock_us_info": ["stk_us_profile"],
            "stock_us_financials": ["stk_us_financials"],
            "stock_us_actions": ["stk_us_actions"],
            "stock_us_1m": ["stk_1m_us"],
        },
    }
    for source, types in expected.items():
        for fetch_type, mapped in types.items():
            assert config.clean_map_for(source, fetch_type) == mapped


def test_us_source_middleware():
    import pandas as pd
    from darwin_cleaner import CleanContext

    ctx = CleanContext(output_key="stk_ohlcv_us", contract=None, rules=None, report=None)

    # massive: epoch-ms `t` -> compact trade_date (UTC)
    df = pd.DataFrame({"t": [1795150800000]})
    assert middlewares.massive_fill_trade_date(
        df, ctx, {"source": "massive"}
    )["trade_date"].tolist() == ["20261120"]

    # yfinance: tz-aware Date -> compact trade_date
    df = pd.DataFrame({"Date": pd.to_datetime(["2026-11-20"]).tz_localize("America/New_York")})
    assert middlewares.yfinance_fill_trade_date(
        df, ctx, {"source": "yfinance"}
    )["trade_date"].tolist() == ["20261120"]


def test_clean_map_for():
    assert config.clean_map_for("baostock", "stock_daily") == [
        "stk_ohlcv",
        "stk_preclose",
        "stk_valuation",
        "stk_turnover",
        "stk_st",
    ]
    assert config.clean_map_for("baostock", "stock_hist") == [
        "stk_ohlcv",
        "stk_preclose",
        "stk_valuation",
        "stk_turnover",
        "stk_st",
    ]
    assert "stk_preclose" in config.clean_map_for("ftshare", "stock_snapshot")
    assert "stk_change_rate" in config.clean_map_for("ftshare", "stock_snapshot")
    assert config.clean_map_for("tushare", "stock_daily") == ["stk_ohlcv"]
    assert config.clean_map_for("massive", "stock_us_daily") == ["stk_ohlcv_us"]
    assert config.clean_map_for("yfinance", "stock_us_info") == ["stk_us_profile"]
    # A deliberately unmapped type still returns no clean outputs.
    assert config.clean_map_for("yfinance", "stock_us_not_configured") == []


# --------------------------------------------------------------- run_clean


def _run(tmp_path: Path, *args: str) -> tuple[int, str]:
    from darwin_fetcher.share.clean import main

    import io, contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(list(args) + ["--root", str(tmp_path)])
    return rc, buf.getvalue()


def test_run_clean_end_to_end(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)

    rc, out = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix())
    assert rc == EXIT_OK, out

    # Machine-readable last line: CLEAN_RESULT\t<exit>\t<unit>\t<outputs_json>
    last = out.strip().splitlines()[-1]
    marker, exit_str, unit, outputs_json = last.split("\t")
    assert marker == cleaner.CLEAN_RESULT_MARKER and exit_str == "0"
    assert unit == "baostock/stock_daily@2026-11-27"
    outputs = json.loads(outputs_json)
    # baostock stock_daily maps to five contracts sharing one raw frame.
    assert [o["clean_type"] for o in outputs] == [
        "stk_ohlcv",
        "stk_preclose",
        "stk_valuation",
        "stk_turnover",
        "stk_st",
    ]
    assert outputs[0]["rows"] == 2
    assert outputs[0]["data_hash"].startswith("sha256:")
    assert not outputs[0]["empty"]

    # Output parquet + sidecar manifest exist; cleaning semantics hold.
    out_path = tmp_path / outputs[0]["path"]
    assert out_path.is_file() and Path(str(out_path) + ".meta.json").is_file()
    df = pd.read_parquet(out_path)
    assert list(df.columns)[:2] == ["symbol", "trade_date"]
    assert set(df["symbol"]) == {"600000.SH", "000001.SZ"}  # action normalization
    assert set(df["trade_date"]) == {"20261127"}  # date compact
    row = df[df["symbol"] == "600000.SH"].iloc[0]
    assert row["close_adj"] == pytest.approx(10.0)  # 10.2 / 1.02
    assert row["change"] == pytest.approx(0.2)  # close - close_adj
    assert row["change_pct"] == pytest.approx(2.0)  # formula re-derivation
    assert row["trade_status"] == 1  # close > 0 and volume > 0


def test_run_clean_ftshare_global_index(tmp_path):
    """End-to-end for the global-index contract: string prices become numbers,
    zero amounts become null, and close_prev is rebuilt from the change amount."""
    date_key = "20261201_20261203"
    manifest_rel = _write_raw(
        tmp_path, "ftshare", "stock_index_global_hist", date_key, FTSHARE_GLOBAL_FRAME
    )
    done = _write_fetch_done(
        tmp_path,
        "ftshare",
        "stock_index_global_hist",
        date_key,
        manifest_rel,
        rows=len(FTSHARE_GLOBAL_FRAME),
        unit_suffix="100.NDX",
    )

    rc, out = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix())
    assert rc == EXIT_OK, out

    outputs = json.loads(out.strip().splitlines()[-1].split("\t")[3])
    assert [o["clean_type"] for o in outputs] == ["stk_index_ohlcv_global"]
    assert outputs[0]["rows"] == 3

    df = pd.read_parquet(tmp_path / outputs[0]["path"]).sort_values("trade_date")
    assert set(df["symbol"]) == {"100.NDX"}  # secid -> symbol
    assert list(df["trade_date"]) == ["20261201", "20261202", "20261203"]
    # Strings became real numbers.
    assert df["close"].dtype.kind == "f"
    assert df["close"].iloc[-1] == pytest.approx(24773.02)
    # close_prev is derived, and matches the prior row's close exactly.
    assert df["close_prev"].iloc[-1] == pytest.approx(24773.02 - 84.01)
    assert df["close_prev"].iloc[-1] == pytest.approx(df["close"].iloc[-2])
    # Percentages keep their reported scale (not multiplied by 100 again).
    assert df["change_pct"].iloc[-1] == pytest.approx(0.34)
    assert df["amplitude"].iloc[-1] == pytest.approx(1.45)
    # A zero amount is "not reported", so it must be null rather than 0.
    assert df["amount"].isna().all()
    # The turnover rate must not be renamed onto amount.
    assert "turnover" not in df.columns
    assert df["volume"].iloc[-1] == 9976972544


def test_run_clean_check_writes_nothing(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)
    rc, out = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix(), "--check")
    assert rc == EXIT_OK
    assert "clean_type" in out and cleaner.CLEAN_RESULT_MARKER not in out
    assert not (tmp_path / "data/clean").exists()


def test_run_clean_exists_gate_and_overwrite(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)
    rel = done.relative_to(tmp_path).as_posix()
    assert _run(tmp_path, "--fetch-done", rel)[0] == EXIT_OK
    # Second pass without --overwrite: existing output is a config error.
    rc, _ = _run(tmp_path, "--fetch-done", rel)
    assert rc == EXIT_CONFIG
    # With --overwrite: replaced.
    rc, _ = _run(tmp_path, "--fetch-done", rel, "--overwrite")
    assert rc == EXIT_OK


def test_run_clean_skips_empty_fetch(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(
        tmp_path, "baostock", "stock_daily", "20261127", manifest_rel, status="empty", rows=0
    )
    rc, _ = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix())
    assert rc == EXIT_SKIP
    assert not (tmp_path / "data/clean").exists()


def test_run_clean_empty_data_writes_empty_output(tmp_path):
    """A fetch that succeeded but replied 0 rows (non-trading day) cleans to an
    empty outcome, not a fault: 0-row parquets are written and the
    CLEAN_RESULT row reports them, so the wrapper tier can mark the unit
    ``empty.`` (retry policy for empty units is downstream's concern)."""
    empty_frame = BAOSTOCK_FRAME.iloc[:0]  # same schema, 0 rows
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", empty_frame)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)
    rc, out = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix())
    assert rc == EXIT_OK, out
    last = out.strip().splitlines()[-1]
    marker, exit_str, unit, outputs_json = last.split("\t")
    assert marker == cleaner.CLEAN_RESULT_MARKER and exit_str == "0"
    outputs = json.loads(outputs_json)
    assert outputs and all(o["rows"] == 0 and o["empty"] for o in outputs)
    # The empty parquets exist on disk with sidecar manifests.
    for o in outputs:
        assert (tmp_path / o["path"]).is_file()
        assert (tmp_path / (o["path"] + ".meta.json")).is_file()


def test_run_clean_skips_unmapped_type(tmp_path):
    # Every configured fetch type now has a mapping; use an unknown type.
    manifest_rel = _write_raw(tmp_path, "finzdata", "stock_us_unmapped", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(
        tmp_path, "finzdata", "stock_us_unmapped", "20261127", manifest_rel,
        unit_suffix="AAPL",
    )
    rc, _ = _run(tmp_path, "--fetch-done", done.relative_to(tmp_path).as_posix())
    assert rc == EXIT_SKIP


def test_run_clean_rejects_invalid_records(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)
    rel = done.relative_to(tmp_path).as_posix()

    # A fail. record is not a done record.
    fail_path = done.parent / f"fail.{done.stem.split('.')[-1]}.json"
    fail_path.write_text("{}", encoding="utf-8", newline="\n")
    rc, _ = _run(tmp_path, "--fetch-done", fail_path.relative_to(tmp_path).as_posix())
    assert rc == EXIT_CONFIG

    # Missing file / missing raw parquet.
    rc, _ = _run(tmp_path, "--fetch-done", "data/done/fetch/none/20261127/done.x.json")
    assert rc == EXIT_CONFIG
    (tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet").unlink()
    rc, _ = _run(tmp_path, "--fetch-done", rel)
    assert rc == EXIT_ERROR


def test_run_clean_clean_type_filter(tmp_path):
    manifest_rel = _write_raw(tmp_path, "baostock", "stock_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(tmp_path, "baostock", "stock_daily", "20261127", manifest_rel)
    rel = done.relative_to(tmp_path).as_posix()
    # A mapped clean type runs even when filtered explicitly.
    rc, out = _run(tmp_path, "--fetch-done", rel, "--clean-type", "stk_ohlcv")
    assert rc == EXIT_OK and "stk_ohlcv" in out
    # An unmapped clean type is a config error.
    rc, _ = _run(tmp_path, "--fetch-done", rel, "--clean-type", "stk_adj")
    assert rc == EXIT_CONFIG


def test_fuyao_statement_rules_rename_only():
    """Statements already arrive with the contract's numeric columns; the
    rules must rename, never rescale. A factor here would silently multiply
    every amount."""
    rules = cleaner.build_rules("fuyao", "stock_finance_income_hist")
    assert rules.mapping["thscode"] == "symbol"
    assert rules.mapping["report_date_ms"] == "report_date"
    assert rules.mapping["research_and_development_expenses"] == "rd_expense"
    assert rules.transform == {}


def test_fuyao_adj_event_adds_exchange_suffix():
    """The event stream returns a bare ticker (600519); the contract wants a
    suffixed symbol, so the transform is load-bearing."""
    rules = cleaner.build_rules("fuyao", "stock_adj_event_hist")
    assert rules.mapping["ticker"] == "symbol"
    assert rules.transform["symbol"].action == "symbol_suffix"


def test_fuyao_hot_heat_is_numeric_and_date_comes_from_unit():
    """heat is a JSON string upstream; leaving it as text fails the `positive`
    contract check. trade_date has no source column at all: the generic
    unit_fill_trade_date owns it now (fuyao's own filler was redundant)."""
    import pandas as pd
    from darwin_cleaner import CleanContext

    rules = cleaner.build_rules("fuyao", "stock_hot_daily")
    assert rules.transform["heat"].action == "to_numeric"
    assert cleaner.resolve_context("fuyao", "stock_hot_daily", {"unit": "20261203"}) == {
        "trade_date": "20261203"
    }

    ctx = CleanContext(output_key="stk_hot", contract=None, rules=None, report=None)
    df = pd.DataFrame({"heat": ["1941909"], "symbol": ["603822.SH"]})
    out = middlewares.unit_fill_trade_date(
        df, ctx, {"source": "fuyao", "trade_date": "20261203"}
    )
    assert out["trade_date"].tolist() == ["20261203"]

    # no unit date declared: the generic filler is a no-op for any source
    df = pd.DataFrame({"heat": ["1"]})
    assert "trade_date" not in middlewares.unit_fill_trade_date(
        df, ctx, {"source": "zzshare"}
    ).columns


def test_clean_symbol_suffix_restores_us_ticker_idempotently():
    import pandas as pd
    from darwin_cleaner import CleanContext

    config.load_config()
    for source, ftype in (
        ("yfinance", "stock_us_hist"),
        ("yfinance", "stock_us_actions"),
        ("finzdata", "stock_us_adj_hist"),
        ("finzdata", "stock_us_valuation"),
        ("massive", "stock_us_hist"),
    ):
        assert cleaner.config.clean_symbol_suffix(source, ftype) == ".US"
    assert cleaner.config.clean_symbol_suffix("yfinance", "gold_us_hist") == ""
    assert cleaner.config.clean_symbol_suffix("ohlcvault", "stock_hk_hist") == ""

    ctx = CleanContext(output_key="stk_ohlcv_us", contract=None, rules=None, report=None)
    overrides = cleaner.middleware_overrides("yfinance", {"symbol": "A"}, ".US")
    assert overrides["unit_fill_symbol"].params["symbol_suffix"] == ".US"
    out = middlewares.unit_fill_symbol(
        pd.DataFrame({"close": [1.0]}), ctx, overrides["unit_fill_symbol"].params
    )
    assert out["symbol"].tolist() == ["A.US"]
    # Already-suffixed values are unchanged.
    out2 = middlewares.unit_fill_symbol(
        pd.DataFrame({"symbol": ["A.US"], "close": [1.0]}),
        ctx,
        overrides["unit_fill_symbol"].params,
    )
    assert out2["symbol"].tolist() == ["A.US"]
