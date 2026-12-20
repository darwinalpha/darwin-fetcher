#tests/unit/test_stamp_shell.py
"""Tests for the shared shell timestamp/path helpers (D26).

These helpers live in bash libraries and use jq, so tests source them directly
with bash rather than importing Python. They pin the contract that every done
record carries the same six stamp fields as the manifest, and that cmd paths
are stored project-relative.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DONE_SH = ROOT / "scripts" / "lib" / "done.sh"
COMMON_SH = ROOT / "scripts" / "lib" / "common.sh"


def _bash(script: str) -> str:
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    return proc.stdout


def _source() -> str:
    return f'source "{COMMON_SH}"; source "{DONE_SH}"; export DFX_PROJECT_DIR=/opt/darwin;'


def test_stamp_json_from_manifest():
    """All six stamp fields are read from a stamped manifest."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".meta.json", delete=False) as fh:
        json.dump({
            "timezone": "Asia/Shanghai",
            "started_at": "2026-12-20T13:42:33+08:00",
            "finished_at": "2026-12-20T13:42:34+08:00",
            "started_at_utc": "2026-12-20T05:42:33Z",
            "finished_at_utc": "2026-12-20T05:42:34Z",
            "duration_seconds": 1.0,
        }, fh)
        path = fh.name
    out = _bash(_source() + f'dfx::done::stamp_json "{path}" "F" "G"')
    data = json.loads(out)
    assert data == {
        "timezone": "Asia/Shanghai",
        "started_at": "2026-12-20T13:42:33+08:00",
        "finished_at": "2026-12-20T13:42:34+08:00",
        "started_at_utc": "2026-12-20T05:42:33Z",
        "finished_at_utc": "2026-12-20T05:42:34Z",
        "duration_seconds": 1.0,
    }


def test_stamp_json_fallback_no_manifest():
    """No manifest -> UTC stamp from the wrapper clock."""
    out = _bash(_source() + 'dfx::done::stamp_json "" "2026-01-01T00:00:00Z" "2026-01-01T00:00:01Z"')
    data = json.loads(out)
    assert data["timezone"] == "UTC"
    assert data["started_at_utc"] == "2026-01-01T00:00:00Z"


def test_command_json_is_portable_no_root():
    """script + --fetch-done are root-relative; --root is dropped entirely."""
    out = _bash(_source() + (
        'dfx::done::command_json "/opt/darwin/scripts/utils/../clean_wrapper.sh" '
        '--fetch-done "/opt/darwin/data/done/fetch/baostock/etf_daily/20260105/done.20260105.json" '
        '--root "/opt/darwin"'
    ))
    cmd = json.loads(out)
    assert cmd == [
        "scripts/clean_wrapper.sh",                        # .. collapsed
        "--fetch-done",
        "data/done/fetch/baostock/etf_daily/20260105/done.20260105.json",
    ]
    assert "--root" not in cmd                             # environment-specific
    assert "/opt/darwin" not in cmd


def test_command_json_drops_root_regardless_of_form():
    """--root and its value are skipped whether absolute, trailing-slash or '.',
    leaving no dangling flag."""
    out = _bash(_source() + (
        'dfx::done::command_json "/opt/darwin/scripts/clean_wrapper.sh" '
        '--fetch-done "/opt/darwin/data/x.json" --root "/opt/darwin/" '
        '--csv --dry-run'
    ))
    cmd = json.loads(out)
    assert cmd == ["scripts/clean_wrapper.sh", "--fetch-done", "data/x.json", "--csv", "--dry-run"]
    assert "--root" not in cmd


def test_normalize_rel_collapses_dotdot():
    out = _bash(_source() + 'dfx::done::normalize_rel "scripts/utils/../clean_wrapper.sh"')
    assert out.strip() == "scripts/clean_wrapper.sh"


def test_command_json_keeps_last_arg_with_sentinel():
    """The last argv element survives serialization (guards jq 1.6/1.7 where
    split() may omit the trailing empty and a bare [:-1] drops a real arg)."""
    out = _bash(_source() + (
        'dfx::done::command_json "scripts/clean_wrapper.sh" '
        '--fetch-done "data/done/fetch/x/done.x.json" --csv'
    ))
    cmd = json.loads(out)
    assert cmd[-1] == "--csv"           # last flag not swallowed
    assert cmd[-2] == "data/done/fetch/x/done.x.json"  # value not swallowed
    assert "__DFX_CMD_END__" not in cmd  # sentinel removed


def test_replay_args_injects_no_root_and_appends_overwrite():
    """replay of a portable cmd emits clean args; --overwrite appended."""
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"cmd": [
            "scripts/clean_wrapper.sh",
            "--fetch-done", "data/done/fetch/x/done.x.json",
        ]}, fh)
        path = fh.name
    out = _bash(_source() + f'dfx::done::replay_args "{path}" "/opt/darwin" clean_wrapper.sh')
    args = out.strip().splitlines()
    assert args == ["--fetch-done", "data/done/fetch/x/done.x.json", "--overwrite"]
    assert "--root" not in args
