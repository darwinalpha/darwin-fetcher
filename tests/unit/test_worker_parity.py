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


def test_failed_unit_is_marked_fail_for_the_worker_breaker(monkeypatch):
    """A non-zero exit becomes FAIL\t<code>: the server counts and recycles."""
    monkeypatch.setattr(fetcher_module, "run_fetch", lambda args, **kwargs: 3)
    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        "/tmp/unused", "0", "0", "0",
    ])
    assert worker_module.handle(payload) == "FAIL\t3"


def test_failed_unit_is_marked_fail_for_the_worker_breaker(monkeypatch):
    """A non-zero exit becomes FAIL\t<code>: the server counts and recycles."""
    monkeypatch.setattr(fetcher_module, "run_fetch", lambda args, **kwargs: 3)
    payload = "|".join([
        "fetch", "baostock", "stock_daily", "2026-11-27", "", "", "", "",
        "/tmp/unused", "0", "0", "0",
    ])
    assert worker_module.handle(payload) == "FAIL\t3"
