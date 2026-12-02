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

from darwin_fetcher import config_loader, cleaner
from darwin_fetcher.constants import (
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_SKIP,
)


@pytest.fixture(scope="module", autouse=True)
def _load_config():
    config_loader.load_config()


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


def test_clean_map_for():
    assert config_loader.clean_map_for("baostock", "stock_daily") == [
        "stk_ohlcv",
        "stk_valuation",
        "stk_turnover",
        "stk_st",
    ]
    assert config_loader.clean_map_for("baostock", "stock_hist") == [
        "stk_ohlcv",
        "stk_valuation",
        "stk_turnover",
        "stk_st",
    ]
    assert config_loader.clean_map_for("tushare", "stock_daily") == ["stk_ohlcv"]
    assert config_loader.clean_map_for("yfinance", "stock_us_daily") == []


# --------------------------------------------------------------- run_clean


def _run(tmp_path: Path, *args: str) -> tuple[int, str]:
    from darwin_fetcher.clean_cli import main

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

    # Machine-readable last line: CLEAN_RESULT\t<exit>\t<unit>\t<fingerprint>\t<outputs_json>
    last = out.strip().splitlines()[-1]
    marker, exit_str, unit, fingerprint, outputs_json = last.split("\t")
    assert marker == cleaner.CLEAN_RESULT_MARKER and exit_str == "0"
    assert unit == "baostock/stock_daily@2026-11-27"
    assert len(fingerprint) == 16  # engine combined fingerprint
    outputs = json.loads(outputs_json)
    # baostock stock_daily maps to four contracts sharing one raw frame.
    assert [o["clean_type"] for o in outputs] == [
        "stk_ohlcv",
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


def test_run_clean_skips_unmapped_type(tmp_path):
    manifest_rel = _write_raw(tmp_path, "yfinance", "stock_us_daily", "20261127", BAOSTOCK_FRAME)
    done = _write_fetch_done(
        tmp_path, "yfinance", "stock_us_daily", "20261127", manifest_rel,
        unit_suffix="2026-11-27",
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
