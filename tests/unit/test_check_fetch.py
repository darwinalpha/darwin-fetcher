"""check_fetch: read-only done/raw consistency report + repair payload."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.utils import check_fetch
from scripts.utils.check_fetch import check, main  # type: ignore[import-not-found]


BASE = "data/done/fetch/baostock/stock_daily/20261127"


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _done(root: Path, name: str, data_rel: str, manifest_rel: str, rows: int = 1) -> None:
    _write(root / BASE / name, {"data_path": data_rel, "manifest_path": manifest_rel})
    _write(root / manifest_rel, {"rows": rows, "status": "success", "params": {"attempts": 2}})


def _raw(root: Path, rel: str, rows: int = 1, status: str = "success") -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(b"parquet")
    meta_path = root / (rel + ".meta.json")
    if not meta_path.exists():  # _done may have written it with attempts=2
        _write(meta_path, {"status": status, "rows": rows, "params": {"attempts": 1}})


def test_clean_tree_reports_no_mismatch(tmp_path: Path):
    root_rel = "data/raw/baostock/stock_daily/20261127/20261127.parquet"
    man_rel = "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
    _done(tmp_path, "done.20261127.json", root_rel, man_rel)
    _raw(tmp_path, root_rel)

    rows = check(tmp_path, "", "", 0, 0)
    assert len(rows) == 1
    assert rows[0]["records"]["done."] == 1
    assert rows[0]["done_no_raw"] == rows[0]["raw_no_done"] == 0
    assert rows[0]["attempts"] == {2: 1}


def test_missing_raw_and_orphan_raw_are_reported(tmp_path: Path):
    _done(tmp_path, "done.A.json", "data/raw/baostock/stock_daily/20261127/A.parquet",
          "data/raw/baostock/stock_daily/20261127/A.parquet.meta.json")
    _raw(tmp_path, "data/raw/baostock/stock_daily/20261127/B.parquet")

    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["done_no_raw"] == 1
    assert rows[0]["raw_no_done"] == 1
    assert rows[0]["examples"]["raw_no_done"][0].endswith("B.parquet")


def test_empty_with_raw_and_suspicious_empty(tmp_path: Path):
    rel = "data/raw/baostock/stock_daily/20261127/C.parquet"
    man = "data/raw/baostock/stock_daily/20261127/C.parquet.meta.json"
    _done(tmp_path, "empty.C.json", rel, man, rows=0)
    _raw(tmp_path, rel, rows=0)

    rows = check(tmp_path, "", "", 0, 0)
    assert rows[0]["records"]["empty."] == 1
    assert rows[0]["empty_with_raw"] == 1
    assert rows[0]["suspicious_empty"] == 1


def test_universe_coverage_reports_missing_symbols(tmp_path: Path, monkeypatch):
    """Live universe replaces .expect; gap becomes repair.missing_symbols."""
    monkeypatch.setattr(check_fetch, "_universe_frame", lambda loop, region: (
        ["000001.SZ", "000002.SZ", "300001.SZ"],
        ["1991-04-03", "1991-01-29", "2026-12-01"],
        ["", "", ""],
    ))
    base = tmp_path / "data/done/fetch/baostock/stock_hist/20261101_20261130"
    _write(base / "done.000001.SZ.json", {"data_path": "", "manifest_path": ""})
    (base / "_complete.json").write_text("{}", encoding="utf-8")

    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    row = next(r for r in rows if r["type"] == "stock_hist")
    # 300001.SZ lists after the range end, so it is not expected here.
    assert row["universe_groups"] == 1
    assert row["universe_expected"] == 2
    assert row["universe_missing"] == 1
    assert rows[0]["_payload"]["repair"]["missing_symbols"] == [{
        "source": "baostock",
        "type": "stock_hist",
        "date_key": "20261101_20261130",
        "symbol": "000002.SZ",
        "date_args": "--start-date 20261101 --end-date 20261130",
    }]


def test_universe_coverage_filters_delisted_and_uses_day_args(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(check_fetch, "_universe_frame", lambda loop, region: (
        ["000001.SZ", "000002.SZ", "000003.SZ"],
        ["", "", ""],
        ["", "20260101", "20270101"],
    ))
    base = tmp_path / "data/done/fetch/baostock/stock_hist/20261127"
    base.mkdir(parents=True, exist_ok=True)
    (base / "_complete.json").write_text("{}", encoding="utf-8")

    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    row = next(r for r in rows if r["type"] == "stock_hist")
    # 000002.SZ delisted before 20261127; 000001.SZ and 000003.SZ are missing.
    assert row["universe_expected"] == 2
    assert row["universe_missing"] == 2
    missing = rows[0]["_payload"]["repair"]["missing_symbols"]
    assert [m["symbol"] for m in missing] == ["000001.SZ", "000003.SZ"]
    assert missing[0]["date_args"] == "--date 20261127"


def test_universe_coverage_ignores_incomplete_groups_and_expect_file(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(check_fetch, "_universe_frame", lambda loop, region: (
        ["000001.SZ"], ["", ""], ["", ""],
    ))
    base = tmp_path / "data/done/fetch/baostock/stock_hist/20241204_20241204"
    base.mkdir(parents=True, exist_ok=True)
    _write(tmp_path / "data/done/fetch/baostock/stock_hist/.expect",
           {"symbols": {"expected": 300}})

    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    assert not rows  # incomplete group + stale .expect create no coverage row

    # A fail.* record is already handled by retry_fail, not missing_symbols.
    (base / "_complete.json").write_text("{}", encoding="utf-8")
    _write(base / "fail.000001.SZ.json", {"data_path": "", "manifest_path": ""})
    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    assert not any(r["universe_missing"] for r in rows)
    assert len(rows[0]["_payload"]["repair"]["retry_fail"]) == 1


def test_backfill_payload_has_full_manifest_fields(tmp_path: Path, capsys):
    """raw_no_done -> repair.backfill with everything the shell needs."""
    rel = "data/raw/tickflow/stock_us_hist/20261001_20261031/AAC.parquet"
    man = rel + ".meta.json"
    _raw(tmp_path, rel, rows=123)

    rc = main(["--root", str(tmp_path), "--json", "--jobs", "2"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["repair"]["backfill"]) == 1
    item = payload["repair"]["backfill"][0]
    assert item["source"] == "tickflow"
    assert item["type"] == "stock_us_hist"
    assert item["date_key"] == "20261001_20261031"
    assert item["filename"] == "AAC"
    assert item["data_path"] == rel
    assert item["manifest_path"] == man
    assert item["status"] == "success"
    assert item["rows"] == 123


def test_retry_fail_payload_carries_replayable_cmd(tmp_path: Path, capsys):
    """fail.* -> repair.retry_fail with cmd for fetch_wrapper --run replay."""
    d = tmp_path / "data/done/fetch/tushare/gold_daily/2025"
    _write(d / "fail.2025-09-30.json", {
        "data_path": "data/raw/tushare/gold_daily/2025/2025-09-30.parquet",
        "manifest_path": "data/raw/tushare/gold_daily/2025/2025-09-30.parquet.meta.json",
        "error": "network timeout",
        "cmd": ["fetch_wrapper.sh", "--source", "tushare", "--type", "gold_daily",
                "--date", "2025-09-30"],
    })
    rc = main(["--root", str(tmp_path), "--json"])
    assert rc == 0  # fail.* is a business outcome, not a structural mismatch
    payload = json.loads(capsys.readouterr().out)
    retry = payload["repair"]["retry_fail"]
    assert len(retry) == 1
    assert retry[0]["filename"] == "2025-09-30"
    assert retry[0]["error"] == "network timeout"
    assert retry[0]["cmd"][-1] == "2025-09-30"


def test_retry_fail_respects_cumulative_attempt_budget(tmp_path: Path, capsys, monkeypatch):
    """Exhausted fail.* records stay reported, but repair_fetch must not replay them."""
    monkeypatch.setattr(check_fetch, "MAX_ATTEMPTS", 3)
    d = tmp_path / "data/done/fetch/baostock/stock_daily"
    for name, attempts, day in [
        ("fail.FRESH.json", 2, "2026-12-25"),      # budget left
        ("fail.EXHAUSTED.json", 3, "2026-12-25"),  # capped permanently
        ("fail.OLD.json", 9, "2020-01-01"),        # capped across days
    ]:
        _write(d / name, {
            "data_path": "", "manifest_path": "", "error": "boom",
            "finished_at_utc": f"{day}T00:00:00Z", "attempts": attempts,
        })
    rc = main(["--root", str(tmp_path), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    names = {r["filename"] for r in payload["repair"]["retry_fail"]}
    assert names == {"FRESH"}
    # exhausted fail records are still visible in the report for diagnosis
    assert payload["summary"][0]["records"]["fail."] == 3


def test_short_symbol_siblings_are_not_collapsed(tmp_path: Path):
    """Regression: C and AAC share a suffix; both must be reported independently."""
    base = "data/raw/tickflow/stock_us_hist/20261001_20261031"
    for sym in ("C", "AAC"):
        _raw(tmp_path, f"{base}/{sym}.parquet")

    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    names = {item["filename"] for item in rows[0]["_payload"]["repair"]["backfill"]}
    assert names == {"C", "AAC"}


def test_since_until_filters_raw_side_too(tmp_path: Path):
    rel = "data/raw/baostock/stock_daily/20261127/A.parquet"
    orphan = tmp_path / rel
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"parquet")
    # Force the raw to look older than the window start.
    import os
    import time
    old = time.mktime(time.strptime("2026-01-01", "%Y-%m-%d"))
    os.utime(orphan, (old, old))

    since = time.mktime(time.strptime("2026-12-01", "%Y-%m-%d"))
    rows = check(tmp_path, "", "", since, 0, include_payload=True)
    if rows:
        assert rows[0]["raw_no_done"] == 0
        assert not rows[0]["_payload"]["repair"]["backfill"]
    rows = check(tmp_path, "", "", 0, 0, include_payload=True)
    assert rows[0]["raw_no_done"] == 1
    assert len(rows[0]["_payload"]["repair"]["backfill"]) == 1
