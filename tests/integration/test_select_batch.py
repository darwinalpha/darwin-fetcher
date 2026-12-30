#tests/integration/test_select_batch.py
"""Offline tests for the select and derive tiers (select_batch.sh + derive_batch.sh).

The python engine (darwin-select) is replaced by a stub via DARWIN_SELECT_BIN
so the batch's diff/wrapper/checkpoint flow runs without network or duckdb.
The slice cache is faked with minimal _slice.json markers so the slice-cache
pass is a no-op; the wrapper's freshness gate only needs input_latest_mtime,
which the batch passes through from the clean scan.

Each clean date lives in its OWN single-day date_key directory so per-date
mtimes are controllable (a range key would expand into every session in the
range and one touched file would stale every covered date at once).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"

# A fake darwin-select: simulates the engine protocol. Every invocation writes
# a SELECT_RESULT line to stdout and an outputs JSON to the select tree the
# wrapper asks for, honoring STUB_SELECT_EXIT / STUB_SELECT_ROWS.
SELECT_STUB = r"""#!/usr/bin/env bash
set -u
CT=""; DATE=""; ROOT="."
while [ $# -gt 0 ]; do
  case "$1" in
    --clean-type) CT="$2" ;;
    --date) DATE="$2" ;;
    --root) ROOT="$2" ;;
  esac
  shift
done
ROOT="${ROOT:-.}"
mkdir -p "$ROOT/data/select/${DATE}/${CT}"
printf '{"schema_version":"1","stage":"select","clean_type":"%s","date":"%s","rows":%s}\n' \
  "$CT" "$DATE" "${STUB_SELECT_ROWS:-5}" > "$ROOT/data/select/${DATE}/${CT}/_manifest.json"
echo "select ${DATE} ${CT}" >> "$ROOT/.stub_select_calls"
case "${STUB_SELECT_EXIT:-0}" in
  0)  printf 'SELECT_RESULT\t0\t%s\t[{"rows":%s,"unit":"%s@%s"}]\n' \
        "$CT" "${STUB_SELECT_ROWS:-5}" "$CT" "$DATE" ;;
  5)  echo "skip: no data covers this date" >&2; exit 5 ;;
  7)  echo "cache unavailable" >&2; exit 7 ;;
  130) exit 130 ;;
  *)  echo "engine failure" >&2; exit 1 ;;
esac
exit 0
"""


@pytest.fixture()
def select_stub(tmp_path: Path) -> Path:
    stub = tmp_path / "stub_darwin_select.sh"
    stub.write_text(SELECT_STUB, encoding="utf-8", newline="\n")
    return stub


@pytest.fixture()
def env(tmp_path: Path, select_stub: Path) -> dict:
    e = os.environ.copy()
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    e["DARWIN_SELECT_BIN"] = select_stub.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    e["DARWIN_FETCHER_JOBS"] = "2"
    e["TMPDIR"] = "/tmp"  # keep the batch's scratch files on a POSIX path
    return e


def run(script: Path, *args: str, env: dict, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", script.as_posix(), *args],
        env=env, cwd=str(cwd or REPO), capture_output=True, text=True, timeout=180,
    )


def make_clean_tree(root: Path, ct: str, dates: list[str], mtime: int = 1700000000) -> None:
    """Synthetic clean parquet tree: one single-day source dir + cache dir per date."""
    for d in dates:
        src = root / "data/clean" / ct / "baostock" / d
        src.mkdir(parents=True, exist_ok=True)
        f = src / f"{d}.parquet"
        f.write_text("dummy", encoding="utf-8", newline="\n")
        os.utime(f, (mtime, mtime))

        cache = root / "data/cache" / ct / "baostock" / d
        cache.mkdir(parents=True, exist_ok=True)
        (cache / f"{d}.parquet").write_text("dummy", encoding="utf-8", newline="\n")
        write_slice_marker(cache, ct, "baostock", d, [d], mtime)


def write_slice_marker(cache: Path, ct: str, source: str, date_key: str,
                       dates: list[str], mtime: int) -> None:
    marker = {
        "schema_version": 2,
        "clean_type": ct,
        "source": source,
        "date_key": date_key,
        "src_files": len(dates),
        "src_rows": 100,
        "src_max_mtime": mtime,
        "src_max_mtime_ns": mtime * 1_000_000_000,
        "rows_by_date": {d: 100 for d in dates},
        "rows_out_of_range": 0,
        "engine": "test",
        "memory_limit": "1GB",
        "threads": 1,
        "compression": "zstd",
        "generated_at": "2026-12-01T00:00:00Z",
    }
    (cache / "_slice.json").write_text(
        json.dumps(marker, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


SELECT_BATCH = SCRIPTS / "select_batch.sh"
DERIVE_BATCH = SCRIPTS / "derive_batch.sh"


class TestSelectBatchDiff:
    def test_print_tasks_lists_all_units_when_done_empty(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124", "20261125"])
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--print-tasks", "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        assert len(lines) == 3
        # E is date DESC
        assert lines[0].split("\t")[0] == "20261125"
        assert lines[2].split("\t")[0] == "20261123"

    def test_run_creates_done_records_and_is_idempotent(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124"])
        # jobs=1 serializes the stub's shared .stub_select_calls append: the
        # product writes per-unit files, so parallel append is only a test
        # harness artifact on Windows.
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY (select) total=2 done=2 empty=0 skip=0 fail=0 other=0" in r.stderr
        done_root = root / "data/done/select"
        assert (done_root / "20261123/done.stk_ohlcv.json").is_file()
        assert (done_root / "20261124/done.stk_ohlcv.json").is_file()
        # second pass: all fresh -> nothing to do
        r2 = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                 "--root", root.as_posix(), env=env)
        assert r2.returncode == 0, r2.stderr
        assert "nothing to do" in r2.stderr
        assert len((root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()) == 2

    def test_check_prints_diff_set(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124", "20261125"])
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--check", "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "select diff set: 3 (date, ct)" in r.stderr

    def test_all_reselects_fresh_units(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124"])
        # jobs=1: the stub appends to a shared calls file (see the idempotency
        # test's note).
        assert run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                   "--root", root.as_posix(), env=env).returncode == 0
        calls = len((root / ".stub_select_calls").read_text(encoding="utf-8").splitlines())
        r = run(SELECT_BATCH, "--all", "--clean-type", "stk_ohlcv",
                "--limit", "1", "--jobs", "1", "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY (select) total=1 done=1" in r.stderr
        assert len((root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()) == calls + 1

    def test_newer_only_reruns_stale_units(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124"])
        assert run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                   "--root", root.as_posix(), env=env).returncode == 0
        # touch 20261124's clean parquet NEWER and refresh its slice marker so
        # slice-cache prep stays a no-op scan
        newer = root / "data/clean/stk_ohlcv/baostock/20261124/20261124.parquet"
        os.utime(newer, (1705000000, 1705000000))
        write_slice_marker(
            root / "data/cache/stk_ohlcv/baostock/20261124",
            "stk_ohlcv", "baostock", "20261124", ["20261124"], 1705000000)
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY (select) total=1 done=1 empty=0 skip=0 fail=0 other=0" in r.stderr

    def test_engine_failure_writes_fail_and_exits_1(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123"])
        env["STUB_SELECT_EXIT"] = "1"
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--root", root.as_posix(), env=env)
        assert r.returncode == 1, r.stderr
        assert "SUMMARY (select) total=1 done=0 empty=0 skip=0 fail=1 other=0" in r.stderr
        assert (root / "data/done/select/20261123/fail.stk_ohlcv.json").is_file()

    def test_exit7_is_per_date_not_per_ct(self, tmp_path, env):
        """A corrupt (source, date_key) must not cancel the ct's other dates."""
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124", "20261125"])
        env["STUB_SELECT_EXIT"] = "7"
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 1, r.stderr  # fail records were written
        assert "CACHE-SKIPPED stk_ohlcv: 3 date(s) unusable" in r.stderr
        assert "BREAKER" not in r.stderr          # 3 < default 5
        calls = (root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 3                    # every date was attempted

    def test_consecutive_cache_failures_trip_the_breaker(self, tmp_path, env):
        """N in a row means the ct's cache as a whole is broken: stop it."""
        root = tmp_path / "root"; root.mkdir()
        make_clean_tree(root, "stk_ohlcv", ["20261123", "20261124", "20261125"])
        env["STUB_SELECT_EXIT"] = "7"
        r = run(SELECT_BATCH, "--clean-type", "stk_ohlcv", "--jobs", "1",
                "--max-cache-fails", "2",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 1, r.stderr
        assert "BREAKER tripped for: stk_ohlcv" in r.stderr
        calls = (root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2                    # third date skipped by the breaker


class TestDeriveBatch:
    """Derive batch (derive_batch.sh): task scan, done records, idempotence, fail path.

    The select stub doubles as the derive engine stub: the wrapper/batch tier
    is stage-agnostic by design, so one stub suffices. The stub honors
    STUB_SELECT_EXIT per invocation, so the same stub can fail derive units.
    """

    def test_derive_runs_after_select_done_tree(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        # Base ct select outputs already exist: the derive scan's candidate
        # dates come from the select done tree, not the clean tree.
        for d in ("20261123", "20261124"):
            sel = root / "data/done/select" / d
            sel.mkdir(parents=True, exist_ok=True)
            (sel / "done.stk_ohlcv.json").write_text(
                json.dumps(
                    {"clean_type": "stk_ohlcv", "input_latest_mtime": 1700000000}
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
        r = run(DERIVE_BATCH, "--clean-type", "stk_close",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "DERIVE-BATCH:" in r.stderr
        assert "SUMMARY (derive) total=2 ok=2" in r.stderr
        # The derive wrapper ran the engine twice (one per date).
        calls = (root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2
        # done records landed under data/done/derive
        assert (root / "data/done/derive/20261123/done.stk_close.json").is_file()
        assert (root / "data/done/derive/20261124/done.stk_close.json").is_file()

    def test_derive_idempotent_when_deps_unchanged(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        for d in ("20261123", "20261124"):
            sel = root / "data/done/select" / d
            sel.mkdir(parents=True, exist_ok=True)
            (sel / "done.stk_ohlcv.json").write_text(
                json.dumps(
                    {"clean_type": "stk_ohlcv", "input_latest_mtime": 1700000000}
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
        assert run(DERIVE_BATCH, "--clean-type", "stk_close",
                   "--root", root.as_posix(), env=env).returncode == 0
        # Second pass: deps mtimes unchanged -> nothing to do (exit 0).
        r2 = run(DERIVE_BATCH, "--clean-type", "stk_close",
                 "--root", root.as_posix(), env=env)
        assert r2.returncode == 0, r2.stderr
        assert "derive: nothing to do" in r2.stderr
        assert len((root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()) == 2

    def test_derive_reruns_when_deps_move(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        for d in ("20261123", "20261124"):
            sel = root / "data/done/select" / d
            sel.mkdir(parents=True, exist_ok=True)
            (sel / "done.stk_ohlcv.json").write_text(
                json.dumps(
                    {"clean_type": "stk_ohlcv", "input_latest_mtime": 1700000000}
                )
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
        assert run(DERIVE_BATCH, "--clean-type", "stk_close",
                   "--root", root.as_posix(), env=env).returncode == 0
        # The lag-0 dep (same date) moved: its select done mtime bumped.
        bumped = root / "data/done/select/20261124/done.stk_ohlcv.json"
        data = json.loads(bumped.read_text(encoding="utf-8"))
        data["input_latest_mtime"] = 1700005000
        bumped.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        r = run(DERIVE_BATCH, "--clean-type", "stk_close",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        # Only the date whose dep moved re-derived (20261124; 20261123's deps
        # are unchanged, and its lag-1 dep maps to nothing on the first date).
        assert "SUMMARY (derive) total=1 ok=1" in r.stderr
        calls = (root / ".stub_select_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 3

    def test_derive_failure_writes_fail_and_exits_1(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        sel = root / "data/done/select/20261123"
        sel.mkdir(parents=True, exist_ok=True)
        (sel / "done.stk_ohlcv.json").write_text(
            json.dumps({"clean_type": "stk_ohlcv", "input_latest_mtime": 1700000000})
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        env["STUB_SELECT_EXIT"] = "1"
        r = run(DERIVE_BATCH, "--clean-type", "stk_close",
                "--root", root.as_posix(), env=env)
        assert r.returncode == 1, r.stderr
        assert "SUMMARY (derive) total=1 ok=0 skip=0 fail=1" in r.stderr
        assert (root / "data/done/derive/20261123/fail.stk_close.json").is_file()


def test_select_wrapper_run_replays_done_record(tmp_path: Path, env: dict) -> None:
    wrapper = SCRIPTS / "select_wrapper.sh"
    root_arg = tmp_path.as_posix()
    r = run(wrapper, "--clean-type", "stk_ohlcv", "--date", "20261127",
            "--root", root_arg, env=env)
    assert r.returncode == 0, r.stderr
    record = tmp_path / "data/done/select/20261127/done.stk_ohlcv.json"
    assert record.is_file()

    r = run(wrapper, "--run", record.as_posix(), "--root", root_arg, env=env)
    assert r.returncode == 0, r.stderr
    assert "WRAPPER_RESULT\t0\tdone.\tstk_ohlcv@20261127" in r.stdout


def test_derive_wrapper_run_replays_done_record(tmp_path: Path, env: dict) -> None:
    wrapper = SCRIPTS / "derive_wrapper.sh"
    root_arg = tmp_path.as_posix()
    r = run(wrapper, "--clean-type", "stk_close", "--date", "20261127",
            "--root", root_arg, env=env)
    assert r.returncode == 0, r.stderr
    record = tmp_path / "data/done/derive/20261127/done.stk_close.json"
    assert record.is_file()

    r = run(wrapper, "--run", record.as_posix(), "--root", root_arg, env=env)
    assert r.returncode == 0, r.stderr
    assert "WRAPPER_RESULT\t0\tdone.\tstk_close@20261127" in r.stdout
