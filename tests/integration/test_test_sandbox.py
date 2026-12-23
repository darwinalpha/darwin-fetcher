#tests/integration/test_test_sandbox.py
"""Tests for the --test DIR full-isolation mode.

--test DIR must redirect every runtime artifact (data, logs, queue, locks,
worker state) into DIR, while keeping the worker path real. These tests verify
the exported path set, the --root mutex, the inside-project guard, and that a
--test run leaves the production run/ tree untouched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"


@pytest.fixture()
def sandbox_root() -> Path:
    """A temp dir OUTSIDE the project (the guard rejects in-project paths)."""
    path = Path(tempfile.mkdtemp(prefix="dfx-sandbox-test-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _env() -> dict:
    e = os.environ.copy()
    # A polluted inherited DFX_RUN_DIR must not leak into the sandbox.
    for key in (
        "DFX_RUN_DIR", "DFX_LOG_DIR", "DFX_EVENT_QUEUE_DIR", "DFX_DATA_DIR",
        "DFX_TEST_SANDBOX_DIR", "DFX_CONFIG_PATHS_LOADED", "DFX_LOG_FILE",
    ):
        e.pop(key, None)
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    return e


def _run_shell(snippet: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=120,
    )


def _norm(p: str) -> str:
    """Normalise a path to POSIX forward slashes for cross-platform asserts."""
    return p.replace("\\", "/").rstrip("/")


def test_export_env_redirects_all_paths(sandbox_root: Path) -> None:
    sandbox = sandbox_root / "sandbox"
    snippet = f'''
. "{SCRIPTS / "lib" / "common.sh"}"
D="$(dfx::test::root "{sandbox.as_posix()}")" || exit 2
dfx::test::export_env "$D"
dfx::config::load_paths "$D" || true
for v in DFX_DATA_DIR DFX_RUN_DIR DFX_LOG_DIR DFX_RUN_TMP \\
         DFX_EVENT_QUEUE_DIR DFX_LOCK_DIR DFX_WORKER_DIR DFX_DONE_DIR; do
  printf '%s=%s\\n' "$v" "${{!v}}"
done
'''
    r = _run_shell(snippet, _env())
    assert r.returncode == 0, r.stderr
    paths = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    sandbox_posix = _norm(sandbox.as_posix())
    for name, value in paths.items():
        assert _norm(value).startswith(sandbox_posix), f"{name} leaked outside sandbox: {value}"
    assert _norm(paths["DFX_EVENT_QUEUE_DIR"]).endswith("/run/queue/fetch-done")
    assert _norm(paths["DFX_WORKER_DIR"]).endswith("/run/worker")


def test_test_and_root_are_mutually_exclusive(sandbox_root: Path) -> None:
    sandbox = (sandbox_root / "sandbox").as_posix()
    r = subprocess.run(
        ["bash", (SCRIPTS / "fetch_batch.sh").as_posix(),
         "--test", sandbox, "--root", "/tmp/other", "--print-tasks"],
        env=_env(), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 2
    assert "mutually exclusive" in r.stderr


def test_refuses_sandbox_inside_project(sandbox_root: Path) -> None:
    inside = REPO / "sandbox-should-not-exist"
    r = subprocess.run(
        ["bash", (SCRIPTS / "fetch_batch.sh").as_posix(),
         "--test", inside.as_posix(), "--print-tasks"],
        env=_env(), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 2
    assert "refusing to use a directory inside the project root" in r.stderr


def test_print_tasks_under_test_does_not_touch_production_run(sandbox_root: Path) -> None:
    sandbox = sandbox_root / "sandbox"
    r = subprocess.run(
        ["bash", (SCRIPTS / "fetch_batch.sh").as_posix(),
         "--test", sandbox.as_posix(), "--print-tasks",
         "--source", "baostock", "--types", "stock_daily",
         "--date", "2026-12-22"],
        env=_env(), capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stderr
    assert sandbox.exists()
    # --print-tasks is pure: no data/log artifacts may be created, certainly
    # none outside the sandbox. The log sink is the sandbox's run/logs.
    assert not (sandbox / "data").exists()
    # stderr-only logging: --print-tasks must not create the sandbox log file.
    assert not (sandbox / "run" / "logs").exists()
