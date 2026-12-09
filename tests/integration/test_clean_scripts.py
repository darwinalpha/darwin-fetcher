#tests/integration/test_clean_scripts.py
"""Offline tests for the clean-stage shell pipeline (wrapper tier).

Mirrors test_scripts.py: the python clean tier may run real (offline, tmp
root) or be replaced by a stub via DARWIN_CLEAN_BIN for gate behaviour.
Fetch done fixtures are synthetic records + raw parquets in tmp_path.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"

CLEAN_STUB = r"""#!/usr/bin/env bash
# Stub darwin-clean: driven by STUB_CLEAN_EXIT / STUB_CLEAN_ROWS.
# Emits a contract-shaped CLEAN_RESULT line on success.
set -u
ROOT="."
while [ $# -gt 0 ]; do
  case "$1" in --root) ROOT="$2" ;; esac
  shift
done
mkdir -p "$ROOT"
echo "clean-call" >> "$ROOT/.stub_clean_calls"
exit_code="${STUB_CLEAN_EXIT:-0}"
rows="${STUB_CLEAN_ROWS:-2}"
if [ "$exit_code" = "130" ]; then exit 130; fi
if [ "$exit_code" = "5" ]; then echo "stub skip" >&2; exit 5; fi
if [ "$exit_code" != "0" ]; then echo "stub clean failure" >&2; exit "$exit_code"; fi
out="data/clean/stk_ohlcv/baostock/20261127/20261127.parquet"
mkdir -p "$ROOT/$(dirname "$out")"
printf 'stub' > "$ROOT/$out"
printf 'CLEAN_RESULT\t0\t%s\t[{"clean_type": "stk_ohlcv", "path": "%s", "rows": %s, "data_hash": "sha256:stub", "empty": false, "data_size_bytes": 4}]\n' \
  "${STUB_UNIT:-stub-unit}" "$out" "$rows"
exit 0
"""


@pytest.fixture()
def clean_stub(tmp_path: Path) -> Path:
    stub = tmp_path / "stub_darwin_clean.sh"
    stub.write_text(CLEAN_STUB, encoding="utf-8", newline="\n")
    return stub


@pytest.fixture()
def env(tmp_path: Path, clean_stub: Path) -> dict:
    e = os.environ.copy()
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    e["DARWIN_CLEAN_BIN"] = clean_stub.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    return e


def run(script: Path, *args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", script.as_posix(), *args],
        env=env, cwd=str(REPO), capture_output=True, text=True, timeout=180,
    )


BAOSTOCK_FRAME = pd.DataFrame(
    {
        "code": ["sh.600000", "sz.000001"],
        "date": ["2026-11-27", "2026-11-27"],
        "open": [10.0, 11.5],
        "high": [10.5, 12.0],
        "low": [9.8, 11.2],
        "close": [10.2, 11.8],
        "preclose": [10.0, 11.7],
        "volume": [100000.0, 200000.0],
        "amount": [1020000.0, 2360000.0],
        "turn": [1.5, 2.5],
        "pctChg": [2.0, 0.85],
        "tradestatus": [1, 1],
        "isST": [0, 0],
    }
)


def write_fixture(root: Path, *, data_hash: str | None = None, source: str = "baostock",
                  fetch_type: str = "stock_daily", date_key: str = "20261127") -> Path:
    """Synthetic fetch done + raw parquet; returns the fetch done path."""
    raw = root / f"data/raw/{source}/{fetch_type}/{date_key}/{date_key}.parquet"
    raw.parent.mkdir(parents=True, exist_ok=True)
    BAOSTOCK_FRAME.to_parquet(raw, index=False)
    digest = data_hash or ("sha256:" + hashlib.sha256(raw.read_bytes()).hexdigest())
    (root / f"data/raw/{source}/{fetch_type}/{date_key}/{date_key}.parquet.meta.json").write_text(
        json.dumps({"schema_version": "1", "status": "success", "rows": len(BAOSTOCK_FRAME),
                    "params": {}, "data_hash": digest, "run_id": "t", "error": ""}),
        encoding="utf-8",
    )
    done_dir = root / f"data/done/fetch/{source}/{fetch_type}/{date_key}"
    done_dir.mkdir(parents=True, exist_ok=True)
    done = done_dir / f"done.{date_key}.json"
    done.write_text(
        json.dumps({
            "schema_version": "1", "stage": "fetch",
            "unit": f"{source}/{fetch_type}@2026-11-27",
            "source": source, "type": fetch_type,
            "exit_code": 0, "status": "success", "rows": len(BAOSTOCK_FRAME),
            "error": "",
            "started_at": "2026-12-02T00:00:00+00:00",
            "finished_at": "2026-12-02T00:00:01+00:00",
            "manifest_path": f"data/raw/{source}/{fetch_type}/{date_key}/{date_key}.parquet.meta.json",
            "data_hash": digest,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return done


def clean_done_record(root: Path, source="baostock", fetch_type="stock_daily",
                      date_key="20261127", prefix="done.") -> dict:
    path = root / f"data/done/clean/{source}/{fetch_type}/{date_key}/{prefix}20261127.json"
    return json.loads(path.read_text(encoding="utf-8"))


class TestSyntax:
    @pytest.mark.parametrize("script", [
        "lib/clean_done.sh", "clean_wrapper.sh",
    ])
    def test_bash_syntax(self, script: str):
        subprocess.run(["bash", "-n", (SCRIPTS / script).as_posix()], check=True, timeout=60)


class TestCleanWrapper:
    WRAPPER = SCRIPTS / "clean_wrapper.sh"

    def test_first_run_writes_done_record(self, tmp_path, env):
        done = write_fixture(tmp_path)
        rel = done.relative_to(tmp_path).as_posix()
        r = run(self.WRAPPER, "--fetch-done", rel, "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr + r.stdout
        assert "WRAPPER_RESULT\t0\tdone.\tbaostock/stock_daily@2026-11-27" in r.stdout
        record = clean_done_record(tmp_path)
        assert record["stage"] == "clean"
        assert record["unit"] == "baostock/stock_daily@2026-11-27"
        assert record["status"] == "success" and record["rows"] == 2
        assert record["source_data_hash"].startswith("sha256:")
        assert "fingerprint" not in record
        assert record["outputs"][0]["clean_type"] == "stk_ohlcv"
        assert record["outputs"][0]["path"] == "data/clean/stk_ohlcv/baostock/20261127/20261127.parquet"
        assert record["fetch_done"] == rel
        assert record["manifest_path"].endswith("20261127.parquet.meta.json")
        assert record["cmd"] and record["cmd"][0].endswith("clean_wrapper.sh")
        assert record["rebuilt"] is False
        # The stub actually ran exactly once.
        assert len((tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_fresh_checkpoint_skips(self, tmp_path, env):
        done = write_fixture(tmp_path)
        args = ["--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix()]
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 6
        assert "WRAPPER_RESULT\t6\tprocessed\t" in r.stdout
        assert "clean checkpoint fresh" in r.stderr
        assert len((tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_hash_staleness_retriggers(self, tmp_path, env):
        done = write_fixture(tmp_path)
        args = ["--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix()]
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        # Raw re-fetched: fetch record's data_hash changed -> clean is stale.
        record = json.loads(done.read_text(encoding="utf-8"))
        record["data_hash"] = "sha256:refetched"
        done.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 0
        assert "WRAPPER_RESULT\t0\tdone.\t" in r.stdout
        fresh = clean_done_record(tmp_path)
        assert fresh["source_data_hash"] == "sha256:refetched"
        assert len((tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()) == 2

    def test_gate_is_hash_only_fingerprint_not_compared(self, tmp_path, env):
        """Hash-only gate by design: a changed/missing fingerprint in the
        record must NOT retrigger (contract changes are re-driven manually
        with --all / --overwrite)."""
        done = write_fixture(tmp_path)
        args = ["--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix()]
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        # Simulate a legacy record whose fingerprint disagrees (or any stale
        # value): the gate ignores the field entirely.
        record = clean_done_record(tmp_path)
        record["fingerprint"] = "outdatedfingerprint"
        path = tmp_path / "data/done/clean/baostock/stock_daily/20261127/done.20261127.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 6  # fresh: no re-clean
        assert len((tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_no_mapping_writes_skip(self, tmp_path, env):
        """No clean mapping: the python tier exits 5 (skip), the wrapper
        records skip. against the real darwin-clean (the stub cannot model
        the no-mapping exit; the wrapper itself no longer resolves mappings)."""
        env["DARWIN_CLEAN_BIN"] = (
            f"{Path(sys.executable).as_posix()} -m darwin_fetcher.share.clean"
        )
        # Use a type that is deliberately absent from config: since 2026-12-06
        # every configured finzdata fetch type has a clean mapping.
        done = write_fixture(tmp_path, source="finzdata", fetch_type="stock_us_unmapped_type")
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 5
        assert "WRAPPER_RESULT\t5\tskip.\tfinzdata/stock_us_unmapped_type@2026-11-27" in r.stdout
        record = clean_done_record(tmp_path, source="finzdata", fetch_type="stock_us_unmapped_type",
                                   prefix="skip.")
        assert record["status"] == "skipped"
        assert record["outputs"] == []

    def test_record_field_failure_is_not_terminal_skip(self, tmp_path, env):
        """A broken python helper (record_field) must be retriable, not a
        permanent skip: the gate cannot verify the hash, so nothing terminal
        is written."""
        done = write_fixture(tmp_path)
        # Fail the record_field JSON reads the wrapper's gate relies on.
        stub = tmp_path / "failing_python.sh"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            'src="$(cat)"\n'
            'case "$src" in\n'
            '  *record_field*|*"json.load"*) echo "simulated python failure" >&2; exit 1 ;;\n'
            'esac\n'
            f'printf "%s" "$src" | "{Path(sys.executable).as_posix()}" "$@"\n',
            encoding="utf-8", newline="\n",
        )
        stub.chmod(0o755)
        broken = dict(env, DARWIN_FETCHER_PYTHON=stub.as_posix())
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=broken)
        assert r.returncode != 0
        assert not list((tmp_path / "data/done/clean").glob("**/skip.*.json"))

    def test_fail_is_always_retried(self, tmp_path, env):
        done = write_fixture(tmp_path)
        args = ["--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix()]
        env["STUB_CLEAN_EXIT"] = "3"
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 3
        assert "WRAPPER_RESULT\t3\tfail.\t" in r.stdout
        record = clean_done_record(tmp_path, prefix="fail.")
        assert record["status"] == "failed" and record["outputs"] == []
        # fail. is not fresh: second pass retries (and succeeds).
        env["STUB_CLEAN_EXIT"] = "0"
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 0 and "WRAPPER_RESULT\t0\tdone.\t" in r.stdout

    def test_exit_0_without_clean_result_fails(self, tmp_path, env):
        done = write_fixture(tmp_path)
        broken = tmp_path / "broken_clean.sh"
        broken.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n")
        env["DARWIN_CLEAN_BIN"] = broken.as_posix()
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0  # python exited 0...
        assert "WRAPPER_RESULT\t0\tfail.\t" in r.stdout  # ...but no CLEAN_RESULT: fail.
        assert clean_done_record(tmp_path, prefix="fail.")["status"] == "failed"

    def test_interrupted_writes_nothing(self, tmp_path, env):
        done = write_fixture(tmp_path)
        env["STUB_CLEAN_EXIT"] = "130"
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 130
        assert "WRAPPER_RESULT\t130\tnone\t" in r.stdout
        assert not (tmp_path / "data/done/clean").exists()

    def test_dry_run_writes_nothing(self, tmp_path, env):
        done = write_fixture(tmp_path)
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), "--dry-run", env=env)
        assert r.returncode == 0
        assert "WRAPPER_RESULT\t0\tdone.\t" in r.stdout
        assert not (tmp_path / "data/done/clean").exists()
        assert len((tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_missing_fetch_done_is_config_error(self, tmp_path, env):
        r = run(self.WRAPPER, "--fetch-done", "nope/done.x.json",
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 2
        assert "WRAPPER_RESULT\t2\tnone\t-" in r.stdout

    def test_real_python_tier_end_to_end(self, tmp_path, env):
        """Gate + record flow against the real darwin-clean (offline)."""
        env["DARWIN_CLEAN_BIN"] = (
            f"{Path(sys.executable).as_posix()} -m darwin_fetcher.share.clean"
        )
        done = write_fixture(tmp_path)
        args = ["--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix()]
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        out_parquet = tmp_path / "data/clean/stk_ohlcv/baostock/20261127/20261127.parquet"
        assert out_parquet.is_file()
        record = clean_done_record(tmp_path)
        # baostock stock_daily now maps to four contracts (2 rows each).
        assert record["status"] == "success" and record["rows"] == 8
        assert record["outputs"][0]["data_hash"].startswith("sha256:")
        # Fresh against the fetch record's hash: second pass skips.
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 6


class TestCleanEvents:
    WRAPPER = SCRIPTS / "clean_wrapper.sh"

    def test_done_emits_clean_event(self, tmp_path, env):
        done = write_fixture(tmp_path)
        queue = tmp_path / "queue" / "clean-done"
        env["DFX_CLEAN_EVENT_QUEUE_DIR"] = queue.as_posix()
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stdout
        payloads = list(queue.glob("pending/*.json"))
        assert len(payloads) == 1
        payload = json.loads(payloads[0].read_text(encoding="utf-8"))
        assert payload["event_kind"] == "clean"
        assert payload["task_id"] == "baostock/stock_daily@2026-11-27"
        assert payload["data_hash"].startswith("sha256:")
        assert payload["manifest_path"].endswith("20261127.parquet.meta.json")

    def test_skip_and_fail_never_emit(self, tmp_path, env):
        done = write_fixture(tmp_path)
        queue = tmp_path / "queue" / "clean-done"
        env["DFX_CLEAN_EVENT_QUEUE_DIR"] = queue.as_posix()
        env["STUB_CLEAN_EXIT"] = "3"
        run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
            "--root", tmp_path.as_posix(), env=env)
        assert list(queue.glob("pending/*.json")) == []

    def test_queue_disabled_is_noop(self, tmp_path, env):
        done = write_fixture(tmp_path)
        r = run(self.WRAPPER, "--fetch-done", done.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0 and "EVENT" not in r.stderr


class TestCleanRunReplay:
    """clean_wrapper.sh --run replays the clean checkpoint's cmd array."""

    WRAPPER = SCRIPTS / "clean_wrapper.sh"

    def _clean_done(self, tmp_path, env):
        done = write_fixture(tmp_path)
        rel = done.relative_to(tmp_path).as_posix()
        r = run(self.WRAPPER, "--fetch-done", rel, "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        return tmp_path / "data/done/clean/baostock/stock_daily/20261127/done.20261127.json"

    def test_run_replays_clean_unit(self, tmp_path, env):
        path = self._clean_done(tmp_path, env)
        r = run(self.WRAPPER, "--run", path.as_posix(), "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\t" in r.stdout
        calls = (tmp_path / ".stub_clean_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2

    def test_run_fetch_record_cleans_directly(self, tmp_path, env):
        fetch_done = write_fixture(tmp_path)
        r = run(self.WRAPPER, "--run", fetch_done.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\t" in r.stdout
