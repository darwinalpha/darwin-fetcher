#tests/integration/test_clean_consumer.py
"""Offline tests for the clean-stage consumer (clean_consumer.sh).

End-to-end: fetch wrapper (stubbed python fetch tier) emits a done event
into a queue; the consumer drains it and cleans the unit through the real
python tier. Also covers foreign/legacy payloads.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_clean_scripts import clean_done_record, write_fixture  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"

# The fetch-tier stub from test_scripts.py: resolves paths + simulates fetch
# outcomes so fetch_wrapper writes a real done record and emits a real event.
import test_scripts as ts  # noqa: E402


@pytest.fixture()
def fetch_env(tmp_path: Path) -> dict:
    e = os.environ.copy()
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    stub = tmp_path / "stub_darwin_fetch.sh"
    stub.write_text(ts.STUB, encoding="utf-8", newline="\n")
    e["DARWIN_FETCHER_BIN"] = stub.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    # The real clean tier, offline (tmp roots only).
    e["DARWIN_CLEAN_BIN"] = f"{Path(sys.executable).as_posix()} -m darwin_fetcher.share.clean"
    return e


def run(script: Path, *args: str, env: dict) -> subprocess.CompletedProcess:
    argv = ["bash", script.as_posix(), *args]
    if script.name == "fetch_batch.sh" and "--no-worker" not in args:
        # These tests stub the *python fetch tier* (DARWIN_FETCHER_BIN). The
        # resident worker calls the real run_fetch in-process instead, so with
        # the default-on worker the stub is bypassed: the pre-seeded raw
        # parquet makes the real fetcher return 6 (EXISTS) with no manifest,
        # commit_unit emits no prefix, and the batch counts a NO-RESULT.
        # Keep the stub contract; the worker path has its own parity tests.
        argv.append("--no-worker")
    return subprocess.run(
        argv, env=env, cwd=str(REPO), capture_output=True, text=True, timeout=300,
    )


def clean_done_path(root: Path, prefix: str = "fail.") -> Path:
    return root / f"data/done/clean/baostock/stock_daily/20261127/{prefix}20261127.json"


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


class TestConsumer:
    CONSUMER = SCRIPTS / "utils" / "clean_consumer.sh"

    def test_fetch_event_drives_clean_end_to_end(self, tmp_path, fetch_env):
        queue = tmp_path / "queue" / "fetch-done"
        fetch_env["DFX_EVENT_QUEUE_DIR"] = queue.as_posix()

        # 1. fetch wrapper (stub python) writes done. + emits the event.
        fetch_wrapper = SCRIPTS / "fetch_wrapper.sh"
        r = run(fetch_wrapper, "--source", "baostock", "--type", "stock_daily",
                "--date", "2026-11-27", "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0, r.stderr
        assert list(queue.glob("pending/*.json")), "fetch event not emitted"

        # The fetch stub writes only the manifest; add the raw parquet it
        # describes so the clean tier has an input (offline, synthetic).
        from test_clean_scripts import BAOSTOCK_FRAME
        raw = tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet"
        BAOSTOCK_FRAME.to_parquet(raw, index=False)

        payload = json.loads(next(queue.glob("pending/*.json")).read_text(encoding="utf-8"))
        assert payload["event_kind"] == "fetch"
        # done_path points at the fetch record for the consumer (project-
        # or root-relative; here the tmp root sits inside the project).
        assert payload["done_path"].endswith(
            "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"
        )

        # 2. consumer drains the queue through the real clean tier.
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0, r.stderr
        assert "consumed=1 acked=1 failed=0" in r.stderr

        # 3. the unit is actually cleaned; the job settled to done/.
        record = json.loads(
            (tmp_path / "data/done/clean/baostock/stock_daily/20261127/done.20261127.json")
            .read_text(encoding="utf-8")
        )
        assert record["status"] == "success" and record["rows"] > 0
        assert (tmp_path / "data/clean/stk_ohlcv/baostock/20261127/20261127.parquet").is_file()
        assert list(queue.glob("done/*.json")) and not list(queue.glob("pending/*.json"))

    def test_batch_default_cleans_as_it_fetches(self, tmp_path, fetch_env):
        """fetch_batch default: queue on + inline consumer, no manual sweep.

        Regression for the incident where fetch_batch never set
        DFX_EVENT_QUEUE_DIR, so no event was emitted and no clean ran.
        """
        from test_clean_scripts import BAOSTOCK_FRAME

        root = tmp_path / "root"; root.mkdir()
        queue = tmp_path / "run/queue/fetch-done"
        # The fetch stub writes a manifest but no parquet; pre-create the raw
        # frame so the real clean tier has an input.
        raw = root / "data/raw/baostock/stock_daily/20261127/20261127.parquet"
        raw.parent.mkdir(parents=True)
        BAOSTOCK_FRAME.to_parquet(raw, index=False)

        fetch_env.pop("DFX_EVENT_QUEUE_DIR", None)
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), env=fetch_env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        # Event was emitted and settled by the inline consumer.
        assert list(queue.glob("done/*.json")), "no fetch-done event was consumed"
        assert not list(queue.glob("pending/*.json")), "event left pending"
        # Clean actually ran in the same batch invocation.
        assert (root / "data/done/clean/baostock/stock_daily/20261127/done.20261127.json").is_file()
        assert (root / "data/clean/stk_ohlcv/baostock/20261127/20261127.parquet").is_file()

    def test_batch_no_clean_skips_consumer(self, tmp_path, fetch_env):
        """--no-clean restores fetch-only behaviour: no events, no clean."""
        root = tmp_path / "root"; root.mkdir()
        queue = tmp_path / "run/queue/fetch-done"
        fetch_env.pop("DFX_EVENT_QUEUE_DIR", None)
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), "--no-clean", env=fetch_env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert not queue.exists() or not list(queue.glob("**/*.json"))
        assert not (root / "data/done/clean").exists()

    def test_second_drain_is_noop(self, tmp_path, fetch_env):
        queue = tmp_path / "queue" / "fetch-done"
        fetch_env["DFX_EVENT_QUEUE_DIR"] = queue.as_posix()
        run(SCRIPTS / "fetch_wrapper.sh", "--source", "baostock", "--type",
            "stock_daily", "--date", "2026-11-27", "--root", tmp_path.as_posix(),
            env=fetch_env)
        for _ in range(2):
            r = run(self.CONSUMER, "--queue", queue.as_posix(),
                    "--root", tmp_path.as_posix(), env=fetch_env)
            assert r.returncode == 0
        assert "consumed=0 acked=0 failed=0" in r.stderr

    def test_repeated_events_for_one_unit_are_acked_without_cleaning_again(
        self, tmp_path, fetch_env
    ):
        """B6: one drain carries a date's events; only the first one cleans.

        The cheap pre-gate acks the rest from the clean checkpoint, so a bulk
        run does not pay a full clean start-up (~1.6s) per duplicate event.
        """
        queue = tmp_path / "queue" / "fetch-done"
        queue.mkdir(parents=True)
        write_fixture(tmp_path)
        done_rel = "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"
        for i in range(3):
            push_payload(fetch_env, queue, f"dup-{i}", {
                "event_kind": "fetch",
                "task_id": "baostock/stock_daily@2026-11-27",
                "done_path": done_rel,
            })
        # Count real clean-tier starts: the wrapper's own log lines go to the
        # log file, not to this process's stderr.
        calls = tmp_path / "clean_calls.txt"
        counter = tmp_path / "clean_counted.sh"
        counter.write_text(
            "#!/usr/bin/env bash\n"
            f'echo x >> "{calls.as_posix()}"\n'
            f'exec "{Path(sys.executable).as_posix()}" -m darwin_fetcher.share.clean "$@"\n',
            encoding="utf-8", newline="\n",
        )
        counter.chmod(0o755)
        fetch_env["DARWIN_CLEAN_BIN"] = counter.as_posix()
        r = run(self.CONSUMER, "--debug", "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), "--max", "3", env=fetch_env)
        assert r.returncode == 0, r.stderr
        assert "consumed=3 acked=3 failed=0" in r.stderr
        assert r.stderr.count("clean checkpoint fresh") == 2, r.stderr
        assert len(calls.read_text(encoding="utf-8").splitlines()) == 1

    def test_stale_lease_is_reaped_and_cleaned(self, tmp_path, fetch_env):
        """A consumer killed mid-job strands its event in leased/; the next
        sweep must reclaim it and finish the clean."""
        import time

        queue = tmp_path / "queue" / "fetch-done"
        queue.mkdir(parents=True)
        done = write_fixture(tmp_path)
        push_payload(fetch_env, queue, "orphan-1", {
            "event_kind": "fetch",
            "task_id": "baostock/stock_daily@2026-11-27",
            "done_path": done.relative_to(tmp_path).as_posix(),
        })
        # Simulate a crashed consumer: claim the job and never settle it.
        snippet = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "worker.sh"}"; '
            f'dfx::worker::load_dsh >/dev/null 2>&1; '
            f'dsh::use queue >/dev/null; '
            f'dsh::queue::lease "{queue.as_posix()}" >/dev/null'
        )
        subprocess.run(["bash", "-c", snippet], env=fetch_env, cwd=str(REPO),
                       check=True, capture_output=True, text=True, timeout=120)
        leased = queue / "leased/orphan-1.json"
        assert leased.is_file()
        old = time.time() - 3600
        os.utime(leased, (old, old))

        r = run(self.CONSUMER, "--debug", "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0, r.stderr
        assert "reaped=1" in r.stderr
        assert "consumed=1 acked=1 failed=0" in r.stderr
        assert not list(queue.glob("leased/*.json"))
        assert list(queue.glob("done/*.json"))
        assert clean_done_path(tmp_path, prefix="done.").is_file()
        assert (tmp_path / "data/clean/stk_ohlcv/baostock/20261127/20261127.parquet").is_file()

    def test_fresh_lease_is_not_stolen(self, tmp_path, fetch_env):
        """A live consumer's fresh lease must survive a sweep."""
        queue = tmp_path / "queue" / "fetch-done"
        queue.mkdir(parents=True)
        push_payload(fetch_env, queue, "live-1", {
            "event_kind": "fetch", "task_id": "t", "done_path": "nope.json",
        })
        snippet = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "worker.sh"}"; '
            f'dfx::worker::load_dsh >/dev/null 2>&1; '
            f'dsh::use queue >/dev/null; '
            f'dsh::queue::lease "{queue.as_posix()}" >/dev/null'
        )
        subprocess.run(["bash", "-c", snippet], env=fetch_env, cwd=str(REPO),
                       check=True, capture_output=True, text=True, timeout=120)
        fetch_env["DFX_QUEUE_LEASE_MINUTES"] = "1"
        r = run(self.CONSUMER, "--debug", "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0, r.stderr
        assert "reaped=" not in r.stderr
        assert "consumed=0 acked=0 failed=0" in r.stderr
        assert (queue / "leased/live-1.json").is_file()

    def test_foreign_payload_acked_untouched(self, tmp_path, fetch_env):
        queue = tmp_path / "queue" / "mixed"
        queue.mkdir(parents=True)
        push_payload(fetch_env, queue, "clean-event-1", {
            "event_kind": "clean", "task_id": "baostock/stock_daily@2026-11-27",
            "done_path": "nope.json",
        })
        r = run(self.CONSUMER, "--debug", "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0
        assert "foreign event_kind=clean" in r.stderr
        assert "consumed=1 acked=1 failed=0" in r.stderr
        assert list(queue.glob("done/*.json"))
        assert not (tmp_path / "data/done/clean").exists()

    def test_legacy_payload_without_done_path_fails(self, tmp_path, fetch_env):
        queue = tmp_path / "queue" / "fetch-done"
        queue.mkdir(parents=True)
        push_payload(fetch_env, queue, "legacy-1", {
            "event_kind": "fetch", "task_id": "baostock/stock_daily@2026-11-27",
        })
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0   # drain succeeds; the job is parked
        assert "payload has no done_path" in r.stderr
        assert "consumed=1 acked=0 failed=1" in r.stderr
        assert list(queue.glob("failed/*.json"))

    def test_failing_clean_parks_job_in_failed(self, tmp_path, fetch_env):
        queue = tmp_path / "queue" / "fetch-done"
        fetch_env["DFX_EVENT_QUEUE_DIR"] = queue.as_posix()
        # Fixture whose raw parquet is missing: the clean tier fails (exit 1).
        done = write_fixture(tmp_path)
        (tmp_path / "data/raw/baostock/stock_daily/20261127/20261127.parquet").unlink()
        push_payload(fetch_env, queue, "broken-1", {
            "event_kind": "fetch",
            "task_id": "baostock/stock_daily@2026-11-27",
            "done_path": done.relative_to(tmp_path).as_posix(),
        })
        r = run(self.CONSUMER, "--queue", queue.as_posix(),
                "--root", tmp_path.as_posix(), env=fetch_env)
        assert r.returncode == 0
        assert "consumed=1 acked=0 failed=1" in r.stderr
        assert list(queue.glob("failed/*.json"))
        assert clean_done_path(tmp_path, prefix="fail.").is_file()
