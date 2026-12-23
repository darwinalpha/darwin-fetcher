#tests/unit/test_migrate_clean_queue.py
"""Regression tests for migrate_old_data.py's clean-queue integration (D25).

The migrate script must mirror fetch_batch.sh: when applying with cleaning
enabled, each wrapper subprocess gets DFX_EVENT_QUEUE_DIR (so its done.
backfill emits a fetch-done event), and a final drain runs clean_consumer.sh.
--no-clean restores the fetch-only behaviour. These tests mock subprocess.run
so no real wrapper/consumer is needed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_UTILS = Path(__file__).resolve().parents[2] / "scripts" / "utils"
MODULE_PATH = SCRIPTS_UTILS / "migrate_old_data.py"


@pytest.fixture(scope="module")
def migrate():
    spec = importlib.util.spec_from_file_location("migrate_old_data", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _unit(tmp_path):
    """Build a minimal Unit with the fields build_manifest reads."""
    base = tmp_path / "done"
    return {
        "source": "baostock", "old_type": "stock_daily", "new_type": "stock_daily",
        "old_path": tmp_path / "old" / "20261214.parquet",
        "new_data": tmp_path / "x.parquet", "new_manifest": tmp_path / "x.meta.json",
        "done_base": base, "date_key": "20261214", "filename": "20261214",
        "cli": {"date": "2026-12-14"},
    }


def test_invoke_wrapper_sets_queue_dir(monkeypatch, migrate, tmp_path):
    """With a queue dir, the wrapper subprocess receives DFX_EVENT_QUEUE_DIR."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="WRAPPER_RESULT 0 done.", stderr="")

    import subprocess
    monkeypatch.setattr(subprocess, "run", fake_run)
    # A fake wrapper file so the guard passes.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "fetch_wrapper.sh").write_text("#!/bin/sh\n", encoding="utf-8")

    unit = SimpleNamespace(**_unit(tmp_path))
    rc, detail = migrate.invoke_wrapper(tmp_path, unit, queue_dir="/tmp/queue/fetch-done")
    assert rc == 0 and "done." in detail
    assert captured["env"]["DFX_EVENT_QUEUE_DIR"] == "/tmp/queue/fetch-done"


def test_invoke_wrapper_no_clean_unsets_queue(monkeypatch, migrate, tmp_path):
    """--no-clean removes any inherited DFX_EVENT_QUEUE_DIR from the wrapper."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="WRAPPER_RESULT 0 done.", stderr="")

    import subprocess
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("DFX_EVENT_QUEUE_DIR", "/tmp/queue/legacy")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "fetch_wrapper.sh").write_text("#!/bin/sh\n", encoding="utf-8")

    unit = SimpleNamespace(**_unit(tmp_path))
    migrate.invoke_wrapper(tmp_path, unit, queue_dir=None)
    assert "DFX_EVENT_QUEUE_DIR" not in captured["env"]


def test_drain_clean_queue_parses_stats(monkeypatch, migrate, tmp_path):
    """The final drain parses the consumer's CONSUMER drained line."""
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout="",
            stderr="CONSUMER drained: consumed=5 acked=4 failed=1\n",
        )

    import subprocess
    monkeypatch.setattr(subprocess, "run", fake_run)
    (tmp_path / "scripts" / "utils").mkdir(parents=True)
    (tmp_path / "scripts" / "utils" / "clean_consumer.sh").write_text(
        "#!/bin/sh\n", encoding="utf-8"
    )

    consumed, acked, failed, detail = migrate.drain_clean_queue(
        tmp_path, "/tmp/queue/fetch-done"
    )
    assert (consumed, acked, failed) == (5, 4, 1)
    assert "rc=0" in detail


def test_no_clean_flag_defaults_off(migrate):
    """--no-clean is opt-in: default keeps cleaning on."""
    args = migrate.parse_args([])
    assert args.no_clean is False
    args = migrate.parse_args(["--no-clean"])
    assert args.no_clean is True


def test_preview_flag_defaults_off(migrate):
    """--preview is opt-in: the 10-line detail is not printed by default."""
    assert migrate.parse_args([]).preview is False
    assert migrate.parse_args(["--preview"]).preview is True


def test_preview_only_prints_when_flagged(migrate, tmp_path, capsys):
    """preview() prints the 10 detail lines only with show_preview=True."""
    unit = SimpleNamespace(**_unit(tmp_path))
    units = [unit] * 12  # more than SCAN_PREVIEW (10)

    # Without --preview: no detail lines in scan mode.
    migrate.preview(units, scan=True, show_preview=False, limit=None, root=tmp_path)
    out = capsys.readouterr().out
    assert "PREVIEW" not in out
    assert "[ 1]" not in out

    # With --preview: header + first 10 lines, capped at SCAN_PREVIEW.
    migrate.preview(units, scan=True, show_preview=True, limit=None, root=tmp_path)
    out = capsys.readouterr().out
    assert out.startswith("PREVIEW (first 10 of 12 conversions)")
    assert "[ 1]" in out and "[10]" in out
    assert "[11]" not in out


def test_scan_mode_still_returns_no_units(migrate, tmp_path):
    """scan=True returns an empty work list regardless of --preview."""
    unit = SimpleNamespace(**_unit(tmp_path))
    assert migrate.preview([unit], scan=True, show_preview=False,
                           limit=None, root=tmp_path) == []
    assert migrate.preview([unit], scan=True, show_preview=True,
                           limit=None, root=tmp_path) == []


def test_default_root_prefers_opt_darwin_when_present(monkeypatch, migrate):
    """--root defaults to /opt/darwin if that dir exists, else cwd."""
    # Patch the module's Path so is_dir() on /opt/darwin is controllable.
    # Match on the path's parts (Windows normalizes "/opt/darwin" differently).
    probe = {"exists": True}

    class ProbePath(Path):
        def is_dir(self):
            return self.parts[-2:] == ("opt", "darwin") and probe["exists"]

    monkeypatch.setattr(migrate, "Path", ProbePath)
    probe["exists"] = True
    assert migrate.default_root() == ProbePath("/opt/darwin")
    probe["exists"] = False
    # cwd() is a classmethod on the patched Path -> returns a ProbePath too.
    assert migrate.default_root() == Path.cwd()


def test_build_manifest_uses_exchange_timezone(migrate, tmp_path):
    """The synthetic manifest mirrors a native fetch manifest's local stamps."""
    from darwin_fetcher import config

    config.load_config()
    data = tmp_path / "x.parquet"
    data.write_bytes(b"not-a-real-parquet-but-hash-only-needs-bytes")
    unit = SimpleNamespace(**_unit(tmp_path))
    manifest = migrate.build_manifest(unit, rows=1, columns=["date"])
    # baostock/stock_daily -> app default Asia/Shanghai (+08:00), full contract.
    assert manifest["timezone"] == "Asia/Shanghai"
    assert manifest["started_at"].endswith("+08:00")
    assert manifest["finished_at"].endswith("+08:00")
    assert manifest["started_at_utc"].endswith("Z")
    assert manifest["finished_at_utc"].endswith("Z")


def test_clean_every_default_and_override(migrate):
    """--clean-every defaults to 10; 0 disables inline drains."""
    assert migrate.parse_args([]).clean_every == 10
    assert migrate.parse_args(["--clean-every", "25"]).clean_every == 25
    assert migrate.parse_args(["--clean-every", "0"]).clean_every == 0


def test_clean_every_negative_rejected(migrate):
    with pytest.raises(SystemExit):
        migrate.parse_args(["--clean-every", "-1"])


def test_apply_units_drains_inline_every_n(monkeypatch, migrate, tmp_path):
    """With clean_every=2 over 5 wrapper-ok units, 2 inline drains fire."""
    drained = []

    def fake_invoke(root, unit, queue_dir=None, worker=None):
        return 0, "WRAPPER_RESULT 0 done."

    def fake_drain(root, queue_dir, report):
        drained.append(report.wrapper_ok)
        return 1, 1, 0

    monkeypatch.setattr(migrate, "invoke_wrapper", fake_invoke)
    monkeypatch.setattr(migrate, "drain_and_record", fake_drain)
    monkeypatch.setattr(migrate, "unit_root", tmp_path)
    # Take the "raw+manifest already present" path so the wrapper still runs.
    monkeypatch.setattr(migrate, "has_valid_manifest", lambda u: True)

    report = migrate.Report()
    units = [SimpleNamespace(**_unit(tmp_path)) for _ in range(5)]
    migrate.apply_units(units, report, queue_dir="/q", clean_every=2)
    # drains after unit 2 and unit 4; unit 5 left for the final sweep
    assert drained == [2, 4]
    assert report.wrapper_ok == 5


def test_clean_every_zero_disables_inline(monkeypatch, migrate, tmp_path):
    monkeypatch.setattr(migrate, "invoke_wrapper", lambda *a, **k: (0, "ok"))
    monkeypatch.setattr(migrate, "has_valid_manifest", lambda u: True)
    monkeypatch.setattr(migrate, "unit_root", tmp_path)
    drained = []
    monkeypatch.setattr(migrate, "drain_and_record",
                        lambda *a: drained.append(1))
    report = migrate.Report()
    units = [SimpleNamespace(**_unit(tmp_path)) for _ in range(5)]
    migrate.apply_units(units, report, queue_dir="/q", clean_every=0)
    assert drained == []


def test_drain_and_record_accumulates(migrate, tmp_path):
    """Multiple drains accumulate into the report (not overwrite)."""
    monkeypatch_calls = []

    def fake_drain(root, queue_dir, worker=None):
        return 2, 1, 1, "rc=0"

    # patch the low-level drain that drain_and_record calls
    import pytest as _pytest
    monkeypatch = _pytest.MonkeyPatch()
    monkeypatch.setattr(migrate, "drain_clean_queue", fake_drain)
    try:
        report = migrate.Report()
        migrate.drain_and_record(tmp_path, "/q", report)
        migrate.drain_and_record(tmp_path, "/q", report)
        assert report.clean_run is True
        assert report.clean_consumed == 4
        assert report.clean_acked == 2
        assert report.clean_failed == 2
    finally:
        monkeypatch.undo()


def test_drain_logs_only_on_failure(monkeypatch, migrate, tmp_path, capsys):
    """Idle and successful drains are silent; only a failed drain is surfaced."""
    monkeypatch.setattr(migrate, "drain_clean_queue",
                        lambda root, queue_dir, worker=None: (0, 0, 0, "rc=0"))
    report = migrate.Report()
    migrate.drain_and_record(tmp_path, "/q", report)
    captured = capsys.readouterr()
    assert "CLEAN QUEUE drain" not in captured.out and not captured.err

    monkeypatch.setattr(migrate, "drain_clean_queue",
                        lambda root, queue_dir, worker=None: (3, 3, 0, "rc=0"))
    migrate.drain_and_record(tmp_path, "/q", report)
    captured = capsys.readouterr()
    assert "CLEAN QUEUE drain" not in captured.out and not captured.err

    monkeypatch.setattr(migrate, "drain_clean_queue",
                        lambda root, queue_dir, worker=None: (3, 2, 1, "rc=0"))
    migrate.drain_and_record(tmp_path, "/q", report)
    captured = capsys.readouterr()
    assert "CLEAN QUEUE drain FAILED" in captured.err
    assert "failed=1" in captured.err


# ---------------------------------------------------------------------------
# Step 1: resident worker
# ---------------------------------------------------------------------------


def test_invoke_wrapper_passes_worker_coords(monkeypatch, migrate, tmp_path):
    """Worker coords reach the wrapper env (and are absent when not started)."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="WRAPPER_RESULT\t0\tdone.", stderr="")

    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", fake_run)
    # A fake wrapper file so the guard passes.
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "fetch_wrapper.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    unit = SimpleNamespace(**_unit(tmp_path))
    worker = {"DFX_WORKER_DIR": "/run/worker", "DFX_WORKER_NAME": "migrate_1"}
    migrate.invoke_wrapper(tmp_path, unit, queue_dir=None, worker=worker)
    assert captured["env"]["DFX_WORKER_DIR"] == "/run/worker"
    assert captured["env"]["DFX_WORKER_NAME"] == "migrate_1"
    migrate.invoke_wrapper(tmp_path, unit, queue_dir=None, worker=None)
    assert "DFX_WORKER_DIR" not in captured["env"]
    assert "DFX_WORKER_NAME" not in captured["env"]


def test_worker_start_parses_coords(monkeypatch, migrate, tmp_path):
    """worker_start parses DIR/NAME from the start_stage shell snippet."""
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=0,
                               stdout="DIR=/run/worker\nNAME=migrate_42\n", stderr="")
    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", fake_run)
    result = migrate.worker_start(tmp_path, {"DFX_RUN_DIR": "/run"})
    assert result == {"DFX_WORKER_DIR": "/run/worker", "DFX_WORKER_NAME": "migrate_42"}


def test_worker_start_failure_is_none(monkeypatch, migrate, tmp_path):
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=3, stdout="", stderr="died before ready")
    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", fake_run)
    assert migrate.worker_start(tmp_path, {}) is None


# ---------------------------------------------------------------------------
# Step 2: --jobs parallel
# ---------------------------------------------------------------------------


def test_jobs_default_and_validation(migrate):
    # Two independent knobs: copy/fetch jobs=2, clean consumers=4. Clean gets
    # more concurrency on purpose so it drains faster than copy produces.
    args = migrate.parse_args([])
    assert args.jobs == 2
    assert args.clean_jobs == 4
    assert migrate.parse_args(["--jobs", "1", "--clean-jobs", "6"]).jobs == 1
    assert migrate.parse_args(["--jobs", "1", "--clean-jobs", "6"]).clean_jobs == 6
    with pytest.raises(SystemExit):
        migrate.parse_args(["--jobs", "0"])
    with pytest.raises(SystemExit):
        migrate.parse_args(["--clean-jobs", "0"])


def test_no_worker_flag(migrate):
    assert migrate.parse_args([]).no_worker is False
    assert migrate.parse_args(["--no-worker"]).no_worker is True


def test_parallel_jobs_runs_all_and_folds_once(monkeypatch, migrate, tmp_path):
    """jobs=4 processes every unit; report counts match serial semantics."""
    seen = []

    def fake_apply(root, unit, queue_dir=None, worker=None):
        seen.append(unit.filename)
        return 0, "WRAPPER_RESULT 0 done."

    monkeypatch.setattr(migrate, "invoke_wrapper", fake_apply)
    monkeypatch.setattr(migrate, "has_valid_manifest", lambda u: True)
    monkeypatch.setattr(migrate, "unit_root", tmp_path)
    report = migrate.Report()
    units = [SimpleNamespace(**_unit(tmp_path)) for _ in range(8)]
    migrate.apply_units(units, report, queue_dir=None, jobs=4)
    assert len(seen) == 8
    assert report.wrapper_ok == 8
    assert report.copied == 0  # all had manifests


# ---------------------------------------------------------------------------
# Step 3: background cleaner
# ---------------------------------------------------------------------------


def test_background_cleaner_flags(migrate):
    args = migrate.parse_args([])
    assert args.no_background_clean is False
    assert args.clean_poll == 0.5
    args = migrate.parse_args(["--no-background-clean", "--clean-poll", "0.2"])
    assert args.no_background_clean is True
    assert args.clean_poll == 0.2
    with pytest.raises(SystemExit):
        migrate.parse_args(["--clean-poll", "0"])


def test_background_cleaner_stops_and_final_sweeps(monkeypatch, migrate, tmp_path):
    """stop() joins the loop and always does one final drain."""
    drains = []

    def fake_drain(root, queue_dir, report, worker=None):
        drains.append(1)
        report.clean_run = True
        report.clean_acked += 1
        return 1, 1, 0

    monkeypatch.setattr(migrate, "drain_and_record", fake_drain)
    report = migrate.Report()
    cleaner = migrate.BackgroundCleaner(tmp_path, "/q", report, poll=0.01)
    cleaner.start()
    import time
    time.sleep(0.05)
    cleaner.stop()
    assert len(drains) >= 2  # at least one loop drain + final sweep
    assert report.clean_run is True
    assert report.clean_acked >= 2


# ---------------------------------------------------------------------------
# Clean-side worker + parallel drain (no backlog)
# ---------------------------------------------------------------------------


def test_drain_clean_queue_passes_clean_worker(monkeypatch, migrate, tmp_path):
    """Clean worker coords reach the consumer env (so clean_wrapper uses it)."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["env"] = kwargs["env"]
        return SimpleNamespace(
            returncode=0,
            stdout="CONSUMER drained: consumed=1 acked=1 failed=0\n", stderr="",
        )

    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", fake_run)
    # A fake consumer file so the guard passes.
    (tmp_path / "scripts" / "utils").mkdir(parents=True)
    (tmp_path / "scripts" / "utils" / "clean_consumer.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    worker = {"DFX_WORKER_DIR": "/run/worker", "DFX_WORKER_NAME": "migrate_clean_1"}
    migrate.drain_clean_queue(tmp_path, "/q", worker=worker)
    assert captured["env"]["DFX_WORKER_DIR"] == "/run/worker"
    assert captured["env"]["DFX_WORKER_NAME"] == "migrate_clean_1"


def test_worker_start_custom_handler(migrate, monkeypatch, tmp_path):
    """worker_start uses the given handler/on_exit/name for the clean worker."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["script"] = cmd[-1]
        return SimpleNamespace(returncode=0, stdout="DIR=/run/worker\nNAME=migrate_clean_1\n", stderr="")

    import subprocess as real_subprocess
    monkeypatch.setattr(real_subprocess, "run", fake_run)
    result = migrate.worker_start(
        tmp_path, {}, handler="darwin_fetcher.worker_stages:handle",
        on_exit="", name="migrate_clean",
    )
    assert result == {"DFX_WORKER_DIR": "/run/worker", "DFX_WORKER_NAME": "migrate_clean_1"}
    assert "darwin_fetcher.worker_stages:handle" in captured["script"]
    assert "migrate_clean_" in captured["script"]


def test_no_clean_worker_flag(migrate):
    assert migrate.parse_args([]).no_clean_worker is False
    assert migrate.parse_args(["--no-clean-worker"]).no_clean_worker is True


def test_background_cleaner_spawns_jobs_threads(monkeypatch, migrate, tmp_path):
    """jobs=4 creates 4 drain threads; each folds results via the lock."""
    monkeypatch.setattr(migrate, "drain_and_record",
                        lambda *a, **k: (0, 0, 0))
    report = migrate.Report()
    cleaner = migrate.BackgroundCleaner(tmp_path, "/q", report, jobs=4, poll=0.01)
    assert len(cleaner._threads) == 4
    cleaner.start()
    import time
    time.sleep(0.03)
    cleaner.stop()
    for thread in cleaner._threads:
        assert not thread.is_alive()


def test_report_merge_clean_thread_safe(migrate):
    """Concurrent merges lose no counts (the lock protects the += updates)."""
    import threading
    report = migrate.Report()
    n_threads, per_thread = 8, 500

    def worker():
        for _ in range(per_thread):
            report.merge_clean(1, 1, 0)

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    expected = n_threads * per_thread
    assert report.clean_consumed == expected
    assert report.clean_acked == expected
    assert report.clean_totals() == (expected, expected, 0)


def test_builtin_type_map_renames_ftshare_realtime_to_snapshot(migrate):
    """ftshare/stock_realtime is the legacy name for stock_snapshot."""
    mapping = migrate.merge_type_map(None)
    assert mapping["ftshare"]["stock_realtime"] == "stock_snapshot"
    assert migrate.map_type("ftshare", "stock_realtime", mapping) == "stock_snapshot"
