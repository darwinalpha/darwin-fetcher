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


def test_build_manifest_uses_exchange_timezone(migrate, tmp_path):
    """The synthetic manifest mirrors a native fetch manifest's local stamps."""
    from darwin_fetcher import config

    config.load_config()
    data = tmp_path / "x.parquet"
    data.write_bytes(b"not-a-real-parquet-but-hash-only-needs-bytes")
    unit = SimpleNamespace(**_unit(tmp_path))
    manifest = migrate.build_manifest(unit, rows=1, columns=["date"])
    # baostock/stock_daily has no explicit exchange -> default CST (+08:00).
    assert manifest["started_at"].endswith("+08:00")
    assert manifest["finished_at"].endswith("+08:00")
