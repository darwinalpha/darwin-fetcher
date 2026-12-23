#tests/integration/test_clean_event_consumer.py
"""Offline tests for the clean-event consumer (clean_event_consumer.sh).

The clean wrapper (real python tier) emits event_kind=clean events; the
consumer drains the queue and maintains per-(clean_type, source) watermark
files. Also covers foreign/legacy payloads and multi-output units.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_clean_scripts import write_fixture  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"


@pytest.fixture()
def env(tmp_path: Path) -> dict:
    e = os.environ.copy()
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    e["DARWIN_CLEAN_BIN"] = f"{Path(sys.executable).as_posix()} -m darwin_fetcher.share.clean"
    # Keep a clean slate: never inherit an outer clean queue.
    e.pop("DFX_CLEAN_EVENT_QUEUE_DIR", None)
    e.pop("DFX_EVENT_QUEUE_DIR", None)
    return e


def run(script: Path, *args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", script.as_posix(), *args],
        env=env, cwd=str(REPO), capture_output=True, text=True, timeout=300,
    )


def push_payload(env: dict, queue: Path, job_id: str, payload: dict) -> None:
    """Push one payload through the darwin-shell queue module."""
    payload_file = queue.parent / f"{job_id}.payload.json"
    payload_file.parent.mkdir(parents=True, exist_ok=True)
    payload_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8", newline="\n")
    snippet = (
        f'export DARWIN_FETCHER_PYTHON="{Path(sys.executable).as_posix()}"; '
        f'. "{SCRIPTS / "lib" / "common.sh"}"; '
        f'. "{SCRIPTS / "lib" / "worker.sh"}"; '
        f'dfx::worker::load_dsh >/dev/null 2>&1; '
        f'dsh::use queue >/dev/null; '
        f'dsh::queue::init "{queue.as_posix()}" >/dev/null; '
        f'dsh::queue::push "{queue.as_posix()}" "{job_id}" "{payload_file.as_posix()}"'
    )
    subprocess.run(["bash", "-c", snippet], env=env, cwd=str(REPO),
                   check=True, capture_output=True, text=True, timeout=120)


def watermark(root: Path, clean_type: str, source: str) -> dict:
    p = root / f"data/done/clean/_watermark/{clean_type}/{source}.json"
    assert p.is_file(), f"missing watermark {p}"
    return json.loads(p.read_text(encoding="utf-8"))


class TestCleanEventConsumer:
    CONSUMER = SCRIPTS / "utils" / "clean_event_consumer.sh"

    def _emit_via_wrapper(self, tmp_path, env):
        """Run the clean wrapper for the fixture unit with the clean event
        queue enabled; returns the queue dir."""
        queue = tmp_path / "queue" / "clean"
        env["DFX_CLEAN_EVENT_QUEUE_DIR"] = queue.as_posix()
        wrapper = SCRIPTS / "clean_wrapper.sh"
        done = write_fixture(tmp_path)
        r = run(wrapper, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr + r.stdout
        return queue

    def test_event_updates_watermark_end_to_end(self, tmp_path, env):
        queue = self._emit_via_wrapper(tmp_path, env)
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WATERMARK drained: consumed=1 acked=1 failed=0" in r.stderr

        # baostock stock_daily maps to four contracts: four watermarks.
        for ct in ("stk_ohlcv", "stk_valuation", "stk_turnover", "stk_st"):
            wm = watermark(tmp_path, ct, "baostock")
            assert wm["clean_type"] == ct and wm["source"] == "baostock"
            assert wm["latest_date_key"] == "20261127"
            assert wm["latest_rows"] == 2
            assert wm["total_done"] == 1
            assert wm["latest_finished_at"]
            assert wm["updated_at"]

    def test_second_event_increments_total(self, tmp_path, env):
        queue = self._emit_via_wrapper(tmp_path, env)
        run(self.CONSUMER, "--queue", queue.as_posix(),
            "--root", tmp_path.as_posix(), env=env)
        # A second clean unit (new date_key) -> total_done 2.
        done = write_fixture(tmp_path, date_key="20261128")
        r = run(SCRIPTS / "clean_wrapper.sh", "--fetch-done",
                done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr + r.stdout
        run(self.CONSUMER, "--queue", queue.as_posix(),
            "--root", tmp_path.as_posix(), env=env)
        wm = watermark(tmp_path, "stk_ohlcv", "baostock")
        assert wm["total_done"] == 2
        assert wm["latest_date_key"] == "20261128"

    def test_queue_empty_exits_clean(self, tmp_path, env):
        queue = tmp_path / "queue" / "clean"
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0
        assert "consumed=0" in r.stderr

    def test_foreign_event_kind_acked_untouched(self, tmp_path, env):
        queue = tmp_path / "queue" / "clean"
        push_payload(env, queue, "job-foreign", {
            "task_id": "x", "event_kind": "fetch", "done_path": "nowhere.json",
        })
        r = run(self.CONSUMER, "--debug", "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0
        assert "foreign event_kind=fetch" in r.stderr
        assert not (tmp_path / "data/done/clean/_watermark").exists()

    def test_missing_done_path_fails_job(self, tmp_path, env):
        queue = tmp_path / "queue" / "clean"
        push_payload(env, queue, "job-legacy", {
            "task_id": "y", "event_kind": "clean",
        })
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0  # drain succeeds; job parked in failed/
        assert "no done_path" in r.stderr
        assert not (tmp_path / "data/done/clean/_watermark").exists()

    def test_rebuild_reconstructs_index_without_queue(self, tmp_path, env):
        queue = self._emit_via_wrapper(tmp_path, env)
        run(self.CONSUMER, "--queue", queue.as_posix(),
            "--root", tmp_path.as_posix(), env=env)

        # A second clean unit -> total_done 2.
        done = write_fixture(tmp_path, date_key="20261128")
        r = run(SCRIPTS / "clean_wrapper.sh", "--fetch-done",
                done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr + r.stdout
        run(self.CONSUMER, "--queue", queue.as_posix(),
            "--root", tmp_path.as_posix(), env=env)

        # A failed unit checkpoint must never enter the index.
        fail_dir = tmp_path / "data/done/clean/baostock/stock_daily/20261129"
        fail_dir.mkdir(parents=True, exist_ok=True)
        (fail_dir / "fail.x.json").write_text(json.dumps({
            "source": "baostock", "unit": "x", "date_key": "20261129",
            "finished_at": "2026-12-03T09:00:00Z",
            "outputs": [{"clean_type": "stk_ohlcv", "rows": 999}],
        }), encoding="utf-8")

        # Corrupt the index: inflated count + a stale (clean_type, source) pair.
        stale = tmp_path / "data/done/clean/_watermark/stale_ct/ghost.json"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text(json.dumps({"clean_type": "stale_ct", "source": "ghost"}),
                         encoding="utf-8")
        wm_path = tmp_path / "data/done/clean/_watermark/stk_ohlcv/baostock.json"
        wm = json.loads(wm_path.read_text(encoding="utf-8"))
        wm["total_done"] = 99
        wm_path.write_text(json.dumps(wm), encoding="utf-8")

        # --rebuild needs no --queue at all.
        r = run(self.CONSUMER, "--rebuild", "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WATERMARK rebuilt: units=2 watermarks=4" in r.stderr
        assert not stale.exists()

        rebuilt = watermark(tmp_path, "stk_ohlcv", "baostock")
        assert rebuilt["total_done"] == 2
        assert rebuilt["latest_date_key"] == "20261128"
        assert rebuilt["latest_rows"] == 2
