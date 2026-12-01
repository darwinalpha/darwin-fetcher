"""Offline tests for the three-tier shell pipeline (stage 3).

The python tier is replaced by a stub via DARWIN_FETCHER_BIN so the wrapper
checkpoint logic (D19: pure function of exit code + manifest) and the batch
orchestration are exercised without any network access. DARWIN_FETCHER_PYTHON
points at the pytest interpreter (the uv venv) so config/calendar imports work.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"

STUB = r"""#!/usr/bin/env bash
# Stub darwin-fetch: resolves paths for daily cross-section types only and
# simulates fetch outcomes driven by STUB_EXIT / STUB_ROWS / STUB_STATUS.
set -u
MODE=""; DATE=""; ROOT="."
while [ $# -gt 0 ]; do
  case "$1" in
    --resolve-paths) MODE="paths" ;;
    --date) DATE="$2" ;;
    --root) ROOT="$2" ;;
  esac
  shift
done
DATE_C="${DATE//-/}"
DATA_REL="data/raw/baostock/stock_daily/${DATE_C}/${DATE_C}.parquet"
MANIFEST_REL="${DATA_REL}.meta.json"
if [ "$MODE" = "paths" ]; then
  printf '%s\t%s\t%s\t%s\n' "$DATA_REL" "$MANIFEST_REL" "$DATE_C" "$DATE_C"
  exit 0
fi
# fetch mode: count invocations, then honor the protocol
mkdir -p "$ROOT"
echo "fetch ${DATE_C}" >> "$ROOT/.stub_calls"
if [ "${STUB_EXIT:-0}" = "130" ]; then exit 130; fi
if [ "${STUB_EXIT:-0}" = "6" ]; then exit 6; fi  # parquet existed: manifest untouched
if [ "${STUB_EXIT:-0}" = "2" ]; then echo "stub config error" >&2; exit 2; fi
mkdir -p "$ROOT/$(dirname "$MANIFEST_REL")"
printf '{"schema_version": "1", "status": "%s", "exit_code": %s, "rows": %s, "data_path": "%s", "error": ""}\n' \
  "${STUB_STATUS:-success}" "${STUB_EXIT:-0}" "${STUB_ROWS:-5}" "$DATA_REL" \
  > "$ROOT/$MANIFEST_REL"
exit "${STUB_EXIT:-0}"
"""


@pytest.fixture()
def stub_bin(tmp_path: Path) -> Path:
    stub = tmp_path / "stub_darwin_fetch.sh"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    return stub


@pytest.fixture()
def env(tmp_path: Path, stub_bin: Path) -> dict:
    e = os.environ.copy()
    e["DARWIN_FETCHER_BIN"] = stub_bin.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    return e


def run(script: Path, *args: str, env: dict, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", script.as_posix(), *args],
        env=env, cwd=str(cwd or REPO), capture_output=True, text=True, timeout=180,
    )


def run_bash_inline(snippet: str, env: dict) -> subprocess.CompletedProcess:
    """Source common.sh + done.sh, then run the snippet."""
    full = (
        f'export DARWIN_FETCHER_PYTHON="{Path(sys.executable).as_posix()}"; '
        f'. "{SCRIPTS / "lib" / "common.sh"}"; '
        f'. "{SCRIPTS / "lib" / "done.sh"}"; {snippet}'
    )
    return subprocess.run(
        ["bash", "-c", full], env=env, capture_output=True, text=True, timeout=120,
    )


class TestSyntax:
    @pytest.mark.parametrize("script", [
        "lib/common.sh", "lib/done.sh", "fetch_wrapper.sh", "fetch_batch.sh",
    ])
    def test_bash_syntax(self, script: str):
        subprocess.run(["bash", "-n", (SCRIPTS / script).as_posix()], check=True, timeout=60)


class TestDoneLib:
    def test_prefix_mapping(self, tmp_path, env):
        r = run_bash_inline(
            'echo "$(dfx::done::prefix_for_exit 0 5)|$(dfx::done::prefix_for_exit 0 0)|'
            '$(dfx::done::prefix_for_exit 5 0)|$(dfx::done::prefix_for_exit 130 0)|'
            '$(dfx::done::prefix_for_exit 1 0)|$(dfx::done::prefix_for_exit 7 0)|'
            '$(dfx::done::prefix_for_exit 3 0)"',
            env,
        )
        assert r.returncode == 0
        assert r.stdout.strip() == "done.|empty.|skip.||fail.|fail.|fail."

    def test_base_path_layout(self, tmp_path, env):
        r = run_bash_inline(
            'dfx::done::base_path /r baostock stock_daily 20261127', env,
        )
        assert r.stdout.strip() == "/r/data/done/fetch/baostock/stock_daily/20261127"

    def test_is_processed_empty_same_day_retriable(self, tmp_path, env):
        # D22: empty. written today is retriable; an older empty. is terminal.
        old_base = tmp_path / "old"
        new_base = tmp_path / "new"
        old_base.mkdir(); new_base.mkdir()
        (old_base / "empty.20261127.json").write_text(
            json.dumps({"finished_at": "2020-01-01T00:00:00Z"}), encoding="utf-8")
        import datetime as _dt
        today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
        today_json = json.dumps({"finished_at": f"{today}T10:00:00Z"})
        (new_base / "empty.20261127.json").write_text(today_json, encoding="utf-8")
        r = run_bash_inline(
            'echo "old=$(dfx::done::is_processed {old}; echo $?)"'
            '; echo "new=$(dfx::done::is_processed {new}; echo $?)"'
            .format(old=old_base.as_posix(), new=new_base.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "old=0" in r.stdout  # terminal
        assert "new=1" in r.stdout  # today's empty: retriable

    def test_checkpoint_scoped_to_filename(self, tmp_path, env):
        # Hist/loop units share one date_key directory; a sibling's checkpoint
        # must never gate (or be wiped by) another unit.
        base = tmp_path / "shared"
        base.mkdir()
        (base / "done.000300.SH.json").write_text("{}", encoding="utf-8")
        r = run_bash_inline(
            'echo "sibling=$(dfx::done::is_processed {base} 000905.SH; echo $?)"'
            '; echo "self=$(dfx::done::is_processed {base} 000300.SH; echo $?)"'
            '; dfx::done::clear {base} 000905.SH; '
            'echo "after_clear_self=$(test -f {base}/done.000300.SH.json && echo 0 || echo 1)"'
            .format(base=base.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "sibling=1" in r.stdout   # sibling not blocked
        assert "self=0" in r.stdout      # own checkpoint blocks
        assert "after_clear_self=0" in r.stdout  # scoped clear kept sibling

    def test_write_mutex_keeps_siblings(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"
        manifest = root / "data/raw/baostock/stock_hist/20261120_20261130/000300.SH.parquet.meta.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps({"status": "success", "rows": 5, "error": ""}), encoding="utf-8")
        base = root / "data/done/fetch/baostock/stock_hist/20261120_20261130"
        base.mkdir(parents=True)
        (base / "done.000905.SH.json").write_text("{}", encoding="utf-8")
        mrel = "data/raw/baostock/stock_hist/20261120_20261130/000300.SH.parquet.meta.json"
        r = run_bash_inline(
            'dfx::done::write {base} 000300.SH "done." fetch baostock stock_hist '
            '"{mrel}" "{mabs}" 0 "S" "F" >/dev/null; '
            'echo "sibling_kept=$(test -f {base}/done.000905.SH.json && echo 0 || echo 1)"'
            .format(base=base.as_posix(), mrel=mrel, mabs=manifest.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "sibling_kept=0" in r.stdout

    def test_is_processed_done_and_skip_terminal(self, tmp_path, env):
        done_base = tmp_path / "d"; done_base.mkdir()
        skip_base = tmp_path / "s"; skip_base.mkdir()
        (done_base / "done.20261127.json").write_text("{}", encoding="utf-8")
        (skip_base / "skip.20261127.json").write_text("{}", encoding="utf-8")
        fail_base = tmp_path / "f"; fail_base.mkdir()
        (fail_base / "fail.20261127.json").write_text(
            json.dumps({"finished_at": "2020-01-01T00:00:00Z"}), encoding="utf-8")
        r = run_bash_inline(
            'echo "done=$(dfx::done::is_processed {d}; echo $?)"'
            '; echo "skip=$(dfx::done::is_processed {s}; echo $?)"'
            '; echo "fail=$(dfx::done::is_processed {f}; echo $?)"'
            .format(d=done_base.as_posix(), s=skip_base.as_posix(),
                    f=fail_base.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "done=0" in r.stdout and "skip=0" in r.stdout
        assert "fail=1" in r.stdout  # fail. is always retriable

    def test_write_reads_manifest_and_is_mutex(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"
        manifest = root / "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            json.dumps({"status": "success", "rows": 42, "error": "", "data_hash": "x"}),
            encoding="utf-8",
        )
        r = run_bash_inline(
            'base="$(dfx::done::base_path {root} baostock stock_daily 20261127)"; '
            'dfx::done::write "$base" 20261127 "fail." fetch baostock stock_daily '
            '"{mrel}" "{mabs}" 1 "S" "F" >/dev/null; '
            'test -f "$base/fail.20261127.json" || {{ echo NO-FAIL; exit 1; }}; '
            'dfx::done::write "$base" 20261127 "done." fetch baostock stock_daily '
            '"{mrel}" "{mabs}" 0 "S" "F" >/dev/null; '
            'echo "files: $(ls "$base" | sort | tr "\\n" " ")"; '
            '"$DARWIN_FETCHER_PYTHON" - "$base/done.20261127.json" <<\'PYEOF\'\n'
            'import json, sys\n'
            'd = json.load(open(sys.argv[1], encoding="utf-8"))\n'
            'print(d["rows"], d["status"], d["stage"], d["exit_code"], "data_hash" in d, d["manifest"].endswith(".meta.json"))\n'
            'PYEOF'
            .format(root=root.as_posix(),
                    mrel="data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json",
                    mabs=manifest.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        lines = r.stdout.strip().splitlines()
        # mutual exclusion: only the done. variant remains
        assert lines[-2] == "files: done.20261127.json "
        # rows/status from manifest, wrapper fields stamped, no field merge
        assert lines[-1] == "42 success fetch 0 False True"

    def test_is_processed_and_fail_count(self, tmp_path, env):
        root = tmp_path / "root"
        r = run_bash_inline(
            'base="$(dfx::done::base_path {root} baostock stock_daily 20261127)"; '
            'dfx::done::is_processed "$base" && {{ echo BAD1; exit 1; }}; '
            'dfx::done::write "$base" u "fail." fetch baostock stock_daily m.json m.json 1 S F >/dev/null; '
            'dfx::done::is_processed "$base" && {{ echo BAD2; exit 1; }}; '
            'echo "fails=$(dfx::done::fail_count "$base")"; '
            'dfx::done::write "$base" u "skip." fetch baostock stock_daily m.json m.json 5 S F >/dev/null; '
            'dfx::done::is_processed "$base" && echo OK-PROCESSED'
            .format(root=root.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        lines = [ln for ln in r.stdout.splitlines() if ln.startswith(("BAD", "OK", "fails"))]
        assert lines == ["fails=1", "OK-PROCESSED"]

    def test_clear_removes_all_variants(self, tmp_path, env):
        root = tmp_path / "root"
        r = run_bash_inline(
            'base="$(dfx::done::base_path {root} s t 20261127)"; '
            'dfx::done::write "$base" u "done." fetch s t m.json m.json 0 S F >/dev/null; '
            'dfx::done::clear "$base"; echo "left=$(ls "$base" 2>/dev/null | wc -l)"'
            .format(root=root.as_posix()),
            env,
        )
        assert r.returncode == 0 and r.stdout.strip() == "left=0"


class TestWrapper:
    WRAPPER = SCRIPTS / "fetch_wrapper.sh"

    @staticmethod
    def wrapper_args(root: Path, date: str, extra: list[str] | None = None) -> list[str]:
        return [
            "--source", "baostock", "--type", "stock_daily",
            "--date", date, "--root", root.as_posix(),
        ] + (extra or [])

    def test_success_writes_done(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_ROWS"] = "7"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\tbaostock/stock_daily@2026-11-27" in r.stdout
        record = json.loads(
            (root / "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json")
            .read_text(encoding="utf-8")
        )
        assert record["rows"] == 7 and record["stage"] == "fetch"

    def test_second_run_short_circuits(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        args = self.wrapper_args(root, "2026-11-27")
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        r = run(self.WRAPPER, *args, env=env)
        assert r.returncode == 6
        assert "WRAPPER_RESULT\t6\tprocessed" in r.stdout
        # exactly one real fetch invocation across both runs
        assert len((root / ".stub_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_empty_rows_writes_empty(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_ROWS"] = "0"; env["STUB_STATUS"] = "empty"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0 and "WRAPPER_RESULT\t0\tempty." in r.stdout

    def test_failure_writes_fail(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "1"; env["STUB_STATUS"] = "failed"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 1 and "WRAPPER_RESULT\t1\tfail." in r.stdout
        assert list((root / "data/done/fetch/baostock/stock_daily/20261127").glob("fail.*.json"))

    def test_skip_exit_writes_skip(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "5"; env["STUB_STATUS"] = "skipped"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 5 and "WRAPPER_RESULT\t5\tskip." in r.stdout

    def test_interrupt_writes_nothing(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "130"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 130 and "WRAPPER_RESULT\t130\tnone" in r.stdout
        assert not list((root / "data/done").rglob("*.json")) if (root / "data/done").exists() else True

    def test_exit6_backfills_done(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        manifest_dir = root / "data/raw/baostock/stock_daily/20261127"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "20261127.parquet.meta.json").write_text(
            json.dumps({"status": "success", "rows": 99}), encoding="utf-8"
        )
        env["STUB_EXIT"] = "6"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "BACKFILL" in r.stderr
        done = root / "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"
        assert json.loads(done.read_text(encoding="utf-8"))["rows"] == 99

    def test_dry_run_writes_no_checkpoint(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27", ["--dry-run"]), env=env)
        assert r.returncode == 0
        assert not (root / "data/done").exists()


class TestBatch:
    BATCH = SCRIPTS / "fetch_batch.sh"

    def test_batch_runs_units_and_aggregates(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        # 2026-11-27 is a Friday trading day, 28-29 weekend, 30 Monday.
        r = run(
            self.BATCH,
            "--source", "baostock", "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-30",
            "--jobs", "2", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY total=2 done=2 empty=0 skip=0 fail=0 other=0" in r.stderr
        done_root = root / "data/done/fetch/baostock/stock_daily"
        assert (done_root / "20261127/done.20261127.json").is_file()
        assert (done_root / "20261130/done.20261130.json").is_file()

    def test_batch_fails_when_a_unit_fails(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "1"; env["STUB_STATUS"] = "failed"
        r = run(
            self.BATCH,
            "--source", "baostock", "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 1
        assert "SUMMARY total=1 done=0 empty=0 skip=0 fail=1 other=0" in r.stderr
        assert "FAILED UNITS" in r.stderr

    def test_batch_skips_processed_units(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        args = [
            "--source", "baostock", "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-27", "--root", root.as_posix(),
        ]
        assert run(self.BATCH, *args, env=env).returncode == 0
        r = run(self.BATCH, *args, env=env)  # second pass: all done -> skip
        assert r.returncode == 0, r.stderr
        assert "SUMMARY total=1 done=0 empty=0 skip=1 fail=0 other=0" in r.stderr
        # only one fetch invocation per unit across both passes
        assert len((root / ".stub_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_batch_ignores_disabled_types(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH,
            "--source", "tickflow", "--types", "stock_hist_1m",
            "--start", "2026-11-27", "--end", "2026-11-27",
            "--symbols", "00700.HK", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "SKIP-TYPE stock_hist_1m: disabled" in r.stderr
        assert "nothing to do" in r.stderr

    def test_batch_matches_across_sources(self, tmp_path, stub_bin, env):
        # No --source: every source enabling stock_daily runs, one serial
        # group per source (old-fetch semantics).
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH,
            "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=1 done=1" in r.stderr
        assert "SUMMARY source=tushare total=1 done=1" in r.stderr
        assert "SUMMARY total=2 done=2" in r.stderr

    def test_batch_source_and_no_source_filters(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH,
            "--source", "tushare", "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=tushare total=1 done=1" in r.stderr
        assert "source=baostock" not in r.stderr

        r = run(
            self.BATCH,
            "--no-source", "tushare", "--types", "stock_daily",
            "--start", "2026-11-27", "--end", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=1 done=1" in r.stderr
        assert "source=tushare" not in r.stderr


class TestCommonLib:
    def test_env_file_loaded_and_existing_wins(self, tmp_path):
        (tmp_path / ".env").write_text(
            "# comment\nDFX_TEST_A=from-file\nDFX_TEST_B='quoted'\n\n"
            "export DFX_TEST_C=exported\n",
            encoding="utf-8", newline="\n",
        )
        e = os.environ.copy()
        e["DFX_PROJECT_DIR"] = tmp_path.as_posix()
        e["DFX_TEST_A"] = "from-env"  # existing env var must win
        full = (
            f'export DFX_PROJECT_DIR="{tmp_path.as_posix()}"; '
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            'echo "$DFX_TEST_A|$DFX_TEST_B|$DFX_TEST_C"'
        )
        r = subprocess.run(["bash", "-c", full], env=e, capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "from-env|quoted|exported"

    def test_py_uses_bin_prefix(self, tmp_path):
        # When DARWIN_FETCHER_BIN wraps an env manager ("X darwin-fetch"),
        # dfx::py must invoke "<X> python ..." in the same environment.
        fake = tmp_path / "fakeenv"
        fake.write_text('#!/usr/bin/env bash\necho "$@"\n',
                        encoding="utf-8", newline="\n")
        fake.chmod(0o755)
        e = os.environ.copy()
        e.pop("DARWIN_FETCHER_PYTHON", None)
        e["DARWIN_FETCHER_BIN"] = f"{fake.as_posix()} darwin-fetch"
        full = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            'dfx::py -c "print(1)"'
        )
        r = subprocess.run(["bash", "-c", full], env=e, capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert r.stdout.split() == ["python", "-c", "print(1)"]

    def test_py_falls_back_to_dfx_python(self, tmp_path):
        e = os.environ.copy()
        e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
        full = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            'dfx::py -c "import sys; print(sys.executable)"'
        )
        r = subprocess.run(["bash", "-c", full], env=e, capture_output=True,
                           text=True, timeout=120)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip().replace("\\", "/") == Path(sys.executable).as_posix()
