"""Worker mode must not change the data: same manifest, same hash, same rows.

The worker exists to remove a cold Python start, not to reinterpret a request.
This test drives the exact same unit through the one-shot CLI path and through
a resident-worker handler and compares the persisted manifests field by field.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from darwin_fetcher import fetcher as fetcher_module
from darwin_fetcher import worker as worker_module


@pytest.fixture
def offline_manager(monkeypatch):
    """Same fake adapter the fetch pipeline tests use: no network I/O."""
    from tests.fakes.fake_adapter import FakeAdapter

    captured = {}

    def fake_register(manager):
        adapter = FakeAdapter()
        manager.register("baostock", lambda: adapter)
        captured["adapter"] = adapter

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    return captured


@pytest.fixture(autouse=True)
def fresh_worker_manager(monkeypatch):
    """A resident manager from another test must not leak into this one."""
    monkeypatch.setattr(worker_module, "_CONFIG_READY", False)
    monkeypatch.setattr(worker_module, "_MANAGER", None)


def _manifest(root: Path) -> dict:
    paths = list(root.glob("data/raw/baostock/stock_daily/*/*.meta.json"))
    assert len(paths) == 1, paths
    return json.loads(paths[0].read_text(encoding="utf-8"))


def test_worker_and_one_shot_are_field_identical(tmp_path: Path, offline_manager):
    one_shot_root = tmp_path / "one_shot"
    worker_root = tmp_path / "worker"
    common = {
        "source": "baostock",
        "type": "stock_daily",
        "date": "2026-11-27",
        "overwrite": False,
        "dry-run": False,
        "csv": False,
    }

    rc_one = fetcher_module.run_fetch({**common, "root": str(one_shot_root)})

    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        worker_root.as_posix(), "0", "0", "0",
    ])
    rc_worker = int(worker_module.handle(payload))

    assert rc_worker == rc_one
    one, warm = _manifest(one_shot_root), _manifest(worker_root)
    # run_id / generated_at are per-call identities, not data; everything else
    # (including the retry attempt count added in §15.14) must match.
    for key in ("status", "rows", "columns", "data_hash", "error", "params"):
        assert one.get(key) == warm.get(key), key
    one_file = next(one_shot_root.glob("data/raw/baostock/stock_daily/*/*.parquet"))
    warm_file = next(worker_root.glob("data/raw/baostock/stock_daily/*/*.parquet"))
    assert one_file.name == warm_file.name


def test_worker_resolve_matches_cli_resolve(tmp_path: Path, offline_manager):
    one_shot_root = tmp_path / "one_shot"
    worker_root = tmp_path / "worker"
    base = {
        "source": "baostock", "type": "stock_daily", "date": "2026-11-27",
        "overwrite": False, "dry-run": False, "csv": False,
    }

    # CLI resolve path: capture stdout of --resolve-paths.
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        fetcher_module.run_fetch({**base, "root": str(one_shot_root), "resolve-paths": True})
    cli_line = buffer.getvalue().strip()

    payload = "|".join([
        "resolve", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        worker_root.as_posix(), "0", "0", "0",
    ])
    assert worker_module.handle(payload) == cli_line


def test_failed_unit_returns_plain_exit_code(monkeypatch):
    """The handler returns a plain code; the server's --fail-codes decides."""
    monkeypatch.setattr(fetcher_module, "run_fetch", lambda args, **kwargs: 3)
    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        "/tmp/unused", "0", "0", "0",
    ])
    assert worker_module.handle(payload) == "3"


def test_worker_fetch_payload_marker_reaches_run_fetch(tmp_path: Path, monkeypatch, offline_manager):
    """A resident worker cannot inherit wrapper env; the 13th payload field carries it."""
    import os
    import pandas as pd
    from tests.fakes.fake_adapter import FakeAdapter

    def fake_register(manager):
        adapter = FakeAdapter(pd.DataFrame())
        manager.register("baostock", lambda: adapter)

    monkeypatch.setattr(fetcher_module, "_register_adapters", fake_register)
    marker = tmp_path / "suspicious.marker"
    monkeypatch.delenv("DFX_SUSPICIOUS_EMPTY_MARKER", raising=False)
    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        tmp_path.as_posix(), "0", "0", "0", marker.as_posix(),
    ])
    assert worker_module.handle(payload) == "0"
    assert marker.read_text(encoding="utf-8").strip() == "1"
    # Per-unit env must not leak into the next request on the same worker.
    assert "DFX_SUSPICIOUS_EMPTY_MARKER" not in os.environ

    # Legacy 12-field payloads stay compatible and clear any stale env value.
    monkeypatch.setenv("DFX_SUSPICIOUS_EMPTY_MARKER", str(tmp_path / "stale.marker"))
    payload_legacy = payload.rsplit("|", 1)[0].replace("2026-11-27", "2026-11-28", 1)
    assert worker_module.handle(payload_legacy) == "0"
    assert not (tmp_path / "stale.marker").exists()
    assert os.environ["DFX_SUSPICIOUS_EMPTY_MARKER"] == str(tmp_path / "stale.marker")


def test_pace_unit_measures_gap_from_previous_collect_end(monkeypatch):
    """Consecutive units of one source keep the exact gap, not gap + latency."""
    slept = []
    monkeypatch.setattr(fetcher_module.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(fetcher_module, "_UNIT_LAST_END", {})

    fetcher_module._pace_unit("baostock", 2.0)  # first unit in this process
    assert slept == [2.0]
    fetcher_module._UNIT_LAST_END["baostock"] = 99.0  # previous ended 1 s ago
    fetcher_module._pace_unit("baostock", 2.0)
    assert slept == [2.0, 1.0]
    fetcher_module._pace_unit("baostock", 0)  # disabled
    assert slept == [2.0, 1.0]


def test_sleep_override_and_config_interval_reach_pacing(tmp_path, offline_manager, monkeypatch):
    """--sleep overrides config rate_limit.interval; neither enters manifest params."""
    gaps = []
    monkeypatch.setattr(fetcher_module, "_pace_unit", lambda src, gap: gaps.append((src, gap)))
    common = {
        "source": "baostock", "type": "stock_daily", "date": "2026-11-27",
        "overwrite": False, "dry-run": False, "csv": False,
    }
    r1 = tmp_path / "cfg"; r1.mkdir()
    assert fetcher_module.run_fetch({**common, "root": str(r1)}) == 0
    r2 = tmp_path / "override"; r2.mkdir()
    assert fetcher_module.run_fetch({**common, "root": str(r2), "sleep": "0.25"}) == 0
    r3 = tmp_path / "off"; r3.mkdir()
    assert fetcher_module.run_fetch({**common, "root": str(r3), "sleep": "0"}) == 0
    assert gaps == [("baostock", 6.0), ("baostock", 0.25), ("baostock", 0.0)]
    assert "sleep" not in _manifest(r2)["params"]


def test_worker_sleep_field_reaches_pacing(tmp_path, offline_manager, monkeypatch):
    """The optional 14th payload field carries --sleep into the resident worker."""
    gaps = []
    monkeypatch.setattr(fetcher_module, "_pace_unit", lambda src, gap: gaps.append((src, gap)))
    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        tmp_path.as_posix(), "0", "0", "0", "", "0.25",
    ])
    assert worker_module.handle(payload) == "0"
    assert gaps == [("baostock", 0.25)]
    assert "sleep" not in _manifest(tmp_path)["params"]
