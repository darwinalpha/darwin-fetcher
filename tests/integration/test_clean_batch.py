#tests/integration/test_clean_batch.py
"""Offline tests for the clean-stage orchestration tier (clean_batch.sh).

Runs the real python tier offline (synthetic fetch done records + raw
parquets in tmp_path); exercises scan/filters/freshness/aggregation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from test_clean_scripts import (
    BAOSTOCK_FRAME,
    clean_done_record,
    write_fixture,
)

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
BATCH = SCRIPTS / "clean_batch.sh"


@pytest.fixture()
def env(tmp_path: Path) -> dict:
    e = os.environ.copy()
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    return e


def run(*args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", BATCH.as_posix(), *args],
        env=env, cwd=str(REPO), capture_output=True, text=True, timeout=600,
    )


def write_tushare_fixture(root: Path, date_key: str = "20261127") -> Path:
    """Tushare-shaped raw parquet (ts_code/pct_chg/vol/...) + fetch done."""
    frame = pd.DataFrame(
        {
            "ts_code": ["600000.SH", "000001.SZ"],
            "trade_date": ["20261127", "20261127"],
            "open": [10.0, 11.5],
            "high": [10.5, 12.0],
            "low": [9.8, 11.2],
            "close": [10.2, 11.8],
            "pre_close": [10.0, 11.7],
            "pct_chg": [2.0, 0.85],
            "vol": [1000.0, 2000.0],     # hands -> *100 = shares
            "amount": [1020.0, 2360.0],  # thousands -> *1000
        }
    )
    raw = root / f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet"
    raw.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(raw, index=False)
    import hashlib

    digest = "sha256:" + hashlib.sha256(raw.read_bytes()).hexdigest()
    (root / f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet.meta.json").write_text(
        json.dumps({"schema_version": "1", "status": "success", "rows": len(frame),
                    "params": {}, "data_hash": digest, "run_id": "t", "error": ""}),
        encoding="utf-8",
    )
    done_dir = root / f"data/done/fetch/tushare/stock_daily/{date_key}"
    done_dir.mkdir(parents=True, exist_ok=True)
    done = done_dir / f"done.{date_key}.json"
    done.write_text(
        json.dumps({
            "schema_version": "1", "stage": "fetch",
            "unit": f"tushare/stock_daily@{date_key}",
            "source": "tushare", "type": "stock_daily",
            "exit_code": 0, "status": "success", "rows": len(frame),
            "error": "",
            "started_at": "2026-12-02T00:00:00+00:00",
            "finished_at": "2026-12-02T00:00:01+00:00",
            "manifest_path": f"data/raw/tushare/stock_daily/{date_key}/{date_key}.parquet.meta.json",
            "data_hash": digest,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return done


def clean_done_path(root: Path, source: str, date_key: str = "20261127",
                    prefix: str = "done.") -> Path:
    return root / f"data/done/clean/{source}/stock_daily/{date_key}/{prefix}{date_key}.json"


class TestSyntax:
    def test_bash_syntax(self):
        subprocess.run(["bash", "-n", BATCH.as_posix()], check=True, timeout=60)


class TestCleanBatch:
    def test_print_tasks_selects_stale_only(self, tmp_path, env):
        done = write_fixture(tmp_path)
        rel = done.relative_to(tmp_path).as_posix()
        args = ["--root", tmp_path.as_posix()]
        r = run(*args, "--print-tasks", env=env)
        assert r.returncode == 0
        lines = r.stdout.strip().splitlines()
        assert lines == [f"baostock/stock_daily@2026-11-27|baostock|{rel}"]

        # Clean it via the wrapper, then the scan sees nothing stale.
        wrapper = SCRIPTS / "clean_wrapper.sh"
        subprocess.run(["bash", wrapper.as_posix(), "--fetch-done", rel,
                        "--root", tmp_path.as_posix()],
                       env=env, cwd=str(REPO), capture_output=True, text=True, timeout=180)
        r = run(*args, "--print-tasks", env=env)
        assert r.returncode == 0 and r.stdout.strip() == ""

    def test_batch_cleans_and_aggregates(self, tmp_path, env):
        # Two baostock dates + one tushare unit, one flat global worker pool.
        write_fixture(tmp_path, date_key="20261126")
        write_fixture(tmp_path, date_key="20261127")
        write_tushare_fixture(tmp_path)
        r = run("--root", tmp_path.as_posix(), "--jobs", "2", env=env)
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY total=3 done=3 empty=0 skip=0 fail=0 other=0" in r.stderr
        assert clean_done_path(tmp_path, "baostock", "20261126").is_file()
        assert clean_done_path(tmp_path, "baostock", "20261127").is_file()
        assert clean_done_path(tmp_path, "tushare").is_file()
        # Second sweep: everything fresh -> nothing to do.
        r = run("--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0
        assert "nothing to do" in r.stderr

    def test_batch_runs_units_in_flat_global_pool(self, tmp_path, env):
        # Global flat scheduling: --jobs N is the total number of parallel
        # units, not N per-source serial groups. Prove it with a copied
        # scripts tree whose clean_wrapper records a start/end timeline.
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        shutil.copytree(SCRIPTS / "lib", scripts / "lib")
        shutil.copy(BATCH, scripts / BATCH.name)
        timeline = tmp_path / "timeline.txt"
        (scripts / "clean_wrapper.sh").write_text(
            "#!/usr/bin/env bash\n"
            "set -u\n"
            'fetch_done=""; while [ $# -gt 0 ]; do\n'
            '  case "$1" in --fetch-done) fetch_done="$2"; shift 2 ;; *) shift ;; esac\n'
            "done\n"
            'tag="$(basename "$fetch_done")"\n'
            'printf "start %s %s\\n" "$tag" "$(date +%s%N)" >> "$STUB_TIMELINE"\n'
            "sleep 0.6\n"
            'printf "end %s %s\\n" "$tag" "$(date +%s%N)" >> "$STUB_TIMELINE"\n'
            'printf "WRAPPER_RESULT\\t0\\tdone.\\t%s\\n" "$tag"\n'
            "exit 0\n",
            encoding="utf-8", newline="\n",
        )
        root = tmp_path / "root"; root.mkdir()
        for day in ("20261125", "20261126", "20261127"):
            write_fixture(root, date_key=day)
        e = env.copy()
        e["STUB_TIMELINE"] = timeline.as_posix()
        e["DFX_PROJECT_DIR"] = REPO.as_posix()
        r = subprocess.run(
            ["bash", (scripts / BATCH.name).as_posix(),
             "--root", root.as_posix(), "--jobs", "3"],
            env=e, cwd=str(REPO), capture_output=True, text=True, timeout=600,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "jobs=3 (max=3)" in r.stderr
        assert "SUMMARY total=3 done=3" in r.stderr

        rows: dict[str, dict[str, int]] = {}
        for line in timeline.read_text(encoding="utf-8").splitlines():
            mode, tag, ts = line.split()
            rows.setdefault(tag, {})[mode] = int(ts)
        assert len(rows) == 3
        overlap = any(
            a["start"] < b["end"] and b["start"] < a["end"]
            for i, a in enumerate(rows.values())
            for b in list(rows.values())[i + 1:]
        )
        assert overlap, f"no parallel overlap: {rows}"

    def test_batch_all_ignores_freshness(self, tmp_path, env):
        write_fixture(tmp_path)
        assert run("--root", tmp_path.as_posix(), env=env).returncode == 0
        r = run("--root", tmp_path.as_posix(), "--all", env=env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY total=1 done=1" in r.stderr

    def test_batch_filters(self, tmp_path, env):
        write_fixture(tmp_path, date_key="20261126")
        write_fixture(tmp_path, date_key="20261127")
        write_tushare_fixture(tmp_path)
        base = ["--root", tmp_path.as_posix(), "--print-tasks"]

        r = run("--source", "baostock", *base, env=env)
        lines = r.stdout.strip().splitlines()
        assert len(lines) == 2 and all("|baostock|" in line for line in lines)

        r = run("--date", "20261127", *base, env=env)
        lines = r.stdout.strip().splitlines()
        assert len(lines) == 2  # baostock 27 + tushare 27
        assert any("|tushare|" in line for line in lines)

        r = run("--clean-type", "stk_ohlcv", *base, env=env)
        assert len(r.stdout.strip().splitlines()) == 3

        # An unmapped clean type selects nothing.
        r = run("--clean-type", "stk_adj", *base, env=env)
        assert r.stdout.strip() == ""

        r = run("--no-types", "stock_daily", *base, env=env)
        assert r.stdout.strip() == ""

    def test_batch_limit(self, tmp_path, env):
        write_fixture(tmp_path, date_key="20261126")
        write_fixture(tmp_path, date_key="20261127")
        r = run("--limit", "1", "--root", tmp_path.as_posix(), "--print-tasks", env=env)
        assert len(r.stdout.strip().splitlines()) == 1

    def test_batch_empty_fetch_excluded(self, tmp_path, env):
        done = write_fixture(tmp_path)
        # A fetch unit that produced no data is recorded under the empty.
        # prefix (D22 protocol) and is not a clean candidate.
        empty = done.parent / f"empty.{done.name[len('done.'):]}"
        done.rename(empty)
        r = run("--root", tmp_path.as_posix(), "--print-tasks", env=env)
        assert r.stdout.strip() == ""

    def test_batch_failing_unit_exits_1(self, tmp_path, env):
        write_fixture(tmp_path)
        # Break the raw parquet so the python tier fails (missing input).
        (tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet").unlink()
        r = run("--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 1
        assert "SUMMARY total=1 done=0 empty=0 skip=0 fail=1 other=0" in r.stderr
        # clean_batch does not forward wrapper output, so it is the single
        # place that reports the failed unit (WARNING); no FAILED UNITS line.
        assert "[WARNING] clean-batch: FAIL baostock/stock_daily@2026-11-27 (exit=" in r.stderr, r.stderr
        assert "FAILED UNITS" not in r.stderr
        assert r.stderr.count("FAIL baostock/stock_daily@2026-11-27") == 1
        assert clean_done_path(tmp_path, "baostock", prefix="fail.").is_file()
