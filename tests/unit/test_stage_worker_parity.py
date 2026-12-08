"""Parity and protocol tests for clean / select / derive resident workers."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path

import pandas as pd
import pytest

from darwin_fetcher import cleaner as cleaner_module
from darwin_fetcher import selector as selector_module
from darwin_fetcher import worker_stages


def _write_clean_fixture(root: Path, date_key: str = "20261127") -> str:
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [date_key, date_key],
            "open": [10.0, 11.5],
            "high": [10.5, 12.0],
            "low": [9.8, 11.2],
            "close": [10.2, 11.8],
            "pre_close": [10.0, 11.7],
            "pct_chg": [2.0, 0.85],
            "vol": [1000.0, 2000.0],
            "amount": [1020.0, 2360.0],
        }
    )
    raw = root / f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet"
    raw.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(raw, index=False)
    digest = "sha256:" + hashlib.sha256(raw.read_bytes()).hexdigest()
    manifest_rel = f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet.meta.json"
    (root / manifest_rel).write_text(
        json.dumps(
            {
                "schema_version": "1",
                "status": "success",
                "rows": len(frame),
                "params": {},
                "data_hash": digest,
                "run_id": "t",
                "error": "",
            }
        ),
        encoding="utf-8",
    )
    done_rel = f"data/done/fetch/tushare/stock_daily/{date_key}/done.{date_key}.json"
    done_abs = root / done_rel
    done_abs.parent.mkdir(parents=True, exist_ok=True)
    done_abs.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "stage": "fetch",
                "unit": f"tushare/stock_daily@{date_key}",
                "source": "tushare",
                "type": "stock_daily",
                "exit_code": 0,
                "status": "success",
                "rows": len(frame),
                "manifest_path": manifest_rel,
                "data_path": f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet",
                "data_hash": digest,
            }
        ),
        encoding="utf-8",
    )
    return done_rel


def _write_adj_clean_fixture(root: Path, date_key: str) -> str:
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": [date_key, date_key],
            "adj_factor": [1.0, 2.0],
        }
    )
    raw = root / f"data/raw/tushare/stock_adj_daily/{date_key}/{date_key}.parquet"
    raw.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(raw, index=False)
    digest = "sha256:" + hashlib.sha256(raw.read_bytes()).hexdigest()
    manifest_rel = f"data/raw/tushare/stock_adj_daily/{date_key}/{date_key}.parquet.meta.json"
    (root / manifest_rel).write_text(
        json.dumps(
            {
                "schema_version": "1",
                "status": "success",
                "rows": len(frame),
                "params": {},
                "data_hash": digest,
                "run_id": "t",
                "error": "",
            }
        ),
        encoding="utf-8",
    )
    done_rel = f"data/done/fetch/tushare/stock_adj_daily/{date_key}/done.{date_key}.json"
    done_abs = root / done_rel
    done_abs.parent.mkdir(parents=True, exist_ok=True)
    done_abs.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "stage": "fetch",
                "unit": f"tushare/stock_adj_daily@{date_key}",
                "source": "tushare",
                "type": "stock_adj_daily",
                "exit_code": 0,
                "status": "success",
                "rows": len(frame),
                "manifest_path": manifest_rel,
                "data_path": f"data/raw/tushare/stock_adj_daily/{date_key}/{date_key}.parquet",
                "data_hash": digest,
            }
        ),
        encoding="utf-8",
    )
    return done_rel


def _parse_resp(resp: str) -> tuple[int, str]:
    if resp.startswith("FAIL\t"):
        resp = resp[len("FAIL\t"):]
    code_str, line = resp.split("\t", 1)
    return int(code_str), line


def test_clean_worker_matches_one_shot(tmp_path: Path) -> None:
    one_root = tmp_path / "one_shot"
    warm_root = tmp_path / "worker"
    done_one = _write_clean_fixture(one_root)
    done_warm = _write_clean_fixture(warm_root)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_one = cleaner_module.run_clean(
            {
                "fetch-done": done_one,
                "root": str(one_root),
                "overwrite": True,
                "csv": False,
                "check": False,
            }
        )
    assert rc_one == 0
    one_line = buf.getvalue().strip()

    resp = worker_stages.handle(
        f"clean|{done_warm}|{warm_root.as_posix()}|1|0|0|"
    )
    code_str, warm_line = resp.split("\t", 1)
    assert int(code_str) == rc_one

    one_outputs = json.loads(one_line.split("\t")[-1])
    warm_outputs = json.loads(warm_line.split("\t")[-1])
    assert len(one_outputs) == len(warm_outputs) >= 1
    for a, b in zip(one_outputs, warm_outputs):
        assert a["clean_type"] == b["clean_type"]
        assert a["rows"] == b["rows"]
        assert a["data_hash"] == b["data_hash"]


def test_select_and_derive_worker_match_one_shot(tmp_path: Path) -> None:
    # First produce clean outputs (stk_ohlcv + stk_adj) in both roots,
    # then select stk_ohlcv/stk_adj and derive stk_close.
    one_root = tmp_path / "one_shot"
    warm_root = tmp_path / "worker"
    for date_key in ("20261126", "20261127"):
        for writer in (_write_clean_fixture, _write_adj_clean_fixture):
            d1 = writer(one_root, date_key)
            d2 = writer(warm_root, date_key)
            assert cleaner_module.run_clean({"fetch-done": d1, "root": str(one_root), "overwrite": True}) == 0
            rc_s, _ = _parse_resp(worker_stages.handle(f"clean|{d2}|{warm_root.as_posix()}|1|0|0|"))
            assert rc_s == 0

    # Select 20261126 & 20261127 for both stk_ohlcv and stk_adj
    for ct in ("stk_ohlcv", "stk_adj"):
        for date_key in ("20261126", "20261127"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_one = selector_module.run_select(
                    {
                        "clean-type": ct,
                        "date": date_key,
                        "root": str(one_root),
                        "overwrite": True,
                        "check": False,
                        "no-equivalence-check": False,
                    }
                )
            assert rc_one == 0
            resp = worker_stages.handle(
                f"select|{ct}|{date_key}|{warm_root.as_posix()}|1|0|0|"
            )
            rc_warm, warm_line = _parse_resp(resp)
            assert rc_warm == rc_one
            one_out = json.loads(buf.getvalue().strip().split("\t")[-1])[0]
            warm_out = json.loads(warm_line.split("\t")[-1])[0]
            assert one_out["rows"] == warm_out["rows"]
            assert one_out["data_hash"] == warm_out["data_hash"]

    # Derive stk_close on 20261127 (uses t and t-1 = 20261126)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_one = selector_module.run_select(
            {
                "clean-type": "stk_close",
                "date": "20261127",
                "root": str(one_root),
                "overwrite": True,
                "check": False,
                "no-equivalence-check": False,
            }
        )
    assert rc_one == 0
    resp = worker_stages.handle(
        f"derive|stk_close|20261127|{warm_root.as_posix()}|1|0|0|"
    )
    rc_warm, warm_line = _parse_resp(resp)
    assert rc_warm == rc_one
    one_out = json.loads(buf.getvalue().strip().split("\t")[-1])[0]
    warm_out = json.loads(warm_line.split("\t")[-1])[0]
    assert one_out["rows"] == warm_out["rows"]
    assert one_out["data_hash"] == warm_out["data_hash"]


def test_stage_worker_marks_nonzero_with_fail_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    # Non-failure business outcomes (0, 5=SKIP, 6=EXISTS) must NOT carry FAIL\t
    monkeypatch.setattr(cleaner_module, "run_clean", lambda args: 5)
    assert worker_stages.handle("clean|a|b|1|0|0|") == "5\t"

    monkeypatch.setattr(selector_module, "run_select", lambda args: 6)
    assert worker_stages.handle("select|stk_ohlcv|20261127|/tmp|1|0|0|") == "6\t"

    # Real failures (1, 2, 7, ...) carry FAIL\t so the server breaker counts them
    monkeypatch.setattr(cleaner_module, "run_clean", lambda args: 1)
    assert worker_stages.handle("clean|a|b|1|0|0|") == "FAIL\t1\t"

    monkeypatch.setattr(selector_module, "run_select", lambda args: 7)
    assert worker_stages.handle("select|stk_ohlcv|20261127|/tmp|1|0|0|") == "FAIL\t7\t"
    assert worker_stages.handle("derive|stk_close|20261127|/tmp|1|0|1|") == "FAIL\t7\t"
