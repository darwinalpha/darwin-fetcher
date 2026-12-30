#tests/integration/test_fetch_batch_fixes.py
"""Regression tests for fetch_batch.sh --limit, per-unit progress and SIGINT.

Covers three production findings:
  1. `--types stock_hist_5m --limit 1` (no --cat) must map to LIMIT_INNER and
     fetch exactly one symbol, not treat it as LIMIT_OUTER=1.
  2. Each executed wrapper's [INFO] completion line reaches stderr (per-unit
     results stay visible while start/process lines are DEBUG-only).
  3. An interrupted run's EXIT trap must not produce a cascade of
     "No such file or directory" from in-flight sub-jobs.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from test_scripts import STUB

REPO = Path(__file__).resolve().parents[2]
BATCH = REPO / "scripts/fetch_batch.sh"


@pytest.fixture()
def stub(tmp_path: Path) -> Path:
    p = tmp_path / "stub_darwin_fetch.sh"
    p.write_text(STUB, encoding="utf-8", newline="\n")
    return p


def _env(stub: Path) -> dict:
    e = os.environ.copy()
    e["DARWIN_FETCHER_BIN"] = stub.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    for key in (
        "DFX_RUN_DIR", "DFX_LOG_DIR", "DFX_EVENT_QUEUE_DIR", "DFX_DATA_DIR",
        "DFX_TEST_SANDBOX_DIR", "DFX_CONFIG_PATHS_LOADED", "DFX_LOG_FILE",
    ):
        e.pop(key, None)
    return e


def test_limit_maps_to_inner_for_hist_types_without_cat(tmp_path: Path, stub: Path) -> None:
    """--types hist + --limit 1 caps the symbol loop even when --cat is absent."""
    sandbox = Path(tempfile.mkdtemp(prefix="dfx-limit-hist-"))
    try:
        r = subprocess.run(
            ["bash", BATCH.as_posix(), "--test", sandbox.as_posix(),
             "--source", "baostock", "--types", "stock_hist_5m",
             "--symbols", "000001.SZ,000002.SZ,000006.SZ,000007.SZ",
             "--date", "2026-12-22", "--limit", "1",
             "--no-worker", "--no-clean", "--sleep", "0"],
            env=_env(stub), cwd=REPO, capture_output=True, text=True, timeout=120,
        )
        assert r.returncode == 0, r.stderr
        calls = sandbox / ".stub_calls"
        lines = calls.read_text().splitlines() if calls.exists() else []
        # One symbol fetched, not all four.
        assert len(lines) == 1, f"--limit 1 should fetch 1 symbol, got {lines}"
    finally:
        import shutil
        shutil.rmtree(sandbox, ignore_errors=True)


def test_per_unit_info_reaches_stderr(tmp_path: Path, stub: Path) -> None:
    """Wrapper [INFO] results reach stderr; process lines require --debug."""
    def run_once(sandbox: Path, extra: list[str]) -> subprocess.CompletedProcess:
        args = ["bash", BATCH.as_posix(), "--test", sandbox.as_posix(),
                "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-12-22", "--no-worker", "--no-clean", "--sleep", "0", *extra]
        return subprocess.run(args, env=_env(stub), cwd=REPO,
                              capture_output=True, text=True, timeout=120)

    sandbox = Path(tempfile.mkdtemp(prefix="dfx-unit-info-"))
    dbg_sandbox = Path(tempfile.mkdtemp(prefix="dfx-unit-debug-"))
    try:
        r = run_once(sandbox, [])
        assert r.returncode == 0, r.stderr
        # The wrapper emits "DONE <UNIT_TAG>" via dfx::log ([INFO]); the batch
        # must forward it to stderr. Start/process lines ("RUN", "SLEEP") are
        # [DEBUG] so default INFO stays concise.
        assert "DONE baostock/stock_daily" in r.stderr, r.stderr
        assert "RUN baostock/stock_daily" not in r.stderr
        assert "SLEEP baostock/stock_daily" not in r.stderr
        assert "WRAPPER_RESULT" not in r.stderr

        dbg = run_once(dbg_sandbox, ["--debug"])
        assert dbg.returncode == 0, dbg.stderr
        assert "RUN baostock/stock_daily" in dbg.stderr, dbg.stderr
        assert "[DEBUG] fetch-batch: logging initialized" in dbg.stderr
    finally:
        import shutil
        shutil.rmtree(sandbox, ignore_errors=True)
        shutil.rmtree(dbg_sandbox, ignore_errors=True)


def test_sigint_does_not_flood_temp_dir_errors(tmp_path: Path, stub: Path) -> None:
    """Interrupting a run must not spray 'No such file or directory'."""
    sandbox = Path(tempfile.mkdtemp(prefix="dfx-sigint-"))
    try:
        e = _env(stub)
        e["STUB_EXIT"] = "130"
        proc = subprocess.Popen(
            ["bash", BATCH.as_posix(), "--test", sandbox.as_posix(),
             "--source", "baostock", "--types", "stock_daily",
             "--symbols", "000001.SZ,000002.SZ,000006.SZ,000007.SZ,000008.SZ,000009.SZ",
             "--date", "2026-12-22", "--no-worker", "--no-clean", "--sleep", "1"],
            env=e, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        time.sleep(3)
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate(timeout=10)
        assert "No such file or directory" not in err, err[-1000:]
    finally:
        import shutil
        shutil.rmtree(sandbox, ignore_errors=True)


def test_auto_symbol_failure_fails_fast_with_clear_error(stub: Path) -> None:
    """A broken darwin_symbols cache must not dispatch a symbol-less unit.

    When ``get_symbols`` raises (e.g. SymbolsSchemaError on duplicate keys),
    the batch used to silently expand to zero items and then report a
    misleading ``Unresolved template placeholder: {symbol}`` from the worker.
    It must instead abort that row with a clear symbol-cache error.
    """
    sandbox = Path(tempfile.mkdtemp(prefix="dfx-symfail-"))
    try:
        py_stub = sandbox / "py_symfail.sh"
        py_stub.write_text(
            "#!/usr/bin/env bash\n"
            'src="$(cat)"\n'
            'if [[ "$src" == *"resolve_symbols"* ]]; then\n'
            '  echo "SymbolsCacheError: refresh failed and no usable cache exists" >&2\n'
            "  exit 1\n"
            "fi\n"
            'f="$(mktemp)"\n'
            'printf "%s\\n" "$src" > "$f"\n'
            'exec "$REAL_PY" "$@" < "$f"\n',
            encoding="utf-8", newline="\n",
        )
        py_stub.chmod(0o755)
        e = _env(stub)
        e["REAL_PY"] = Path(sys.executable).as_posix()
        e["DARWIN_FETCHER_PYTHON"] = py_stub.as_posix()
        r = subprocess.run(
            ["bash", BATCH.as_posix(), "--test", sandbox.as_posix(),
             "--source", "baostock", "--types", "stock_hist_5m",
             "--last-month", "--limit", "1",
             "--no-worker", "--no-clean", "--sleep", "0"],
            env=e, cwd=REPO, capture_output=True, text=True, timeout=120,
        )
        assert r.returncode != 0, r.stderr
        assert "auto symbol resolution failed" in r.stderr, r.stderr[-1500:]
        assert "Unresolved template placeholder" not in r.stderr, r.stderr[-1500:]
    finally:
        import shutil
        shutil.rmtree(sandbox, ignore_errors=True)


def test_last_month_anchors_on_first_of_month(tmp_path: Path) -> None:
    """--last-month on Dec 31 resolves to November, not December (GNU date overflow)."""
    e = _env(tmp_path / "unused_stub")
    # darwin-shell honours DARWIN_SH_NOW for a frozen "today" (epoch seconds).
    ts = subprocess.run(
        ["date", "-d", "2026-12-31 12:00:00", "+%s"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    e["DARWIN_SH_NOW"] = ts
    r = subprocess.run(
        ["bash", BATCH.as_posix(), "--test", tmp_path.as_posix(),
         "--source", "baostock", "--types", "stock_hist_5m",
         "--last-month", "--symbols", "000001.SZ", "--limit", "1",
         "--print-tasks"],
        env=e, cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, r.stderr
    assert "2026-11-01" in r.stdout and "2026-11-30" in r.stdout, r.stdout
    assert "2026-12-01" not in r.stdout, r.stdout
