#tests/integration/test_scripts.py
"""Offline tests for the three-tier shell pipeline (stage 3).

The python tier is replaced by a stub via DARWIN_FETCHER_BIN so the wrapper
checkpoint logic (D19: pure function of exit code + manifest) and the batch
orchestration are exercised without any network access. DARWIN_FETCHER_PYTHON
points at the pytest interpreter (the uv venv) so config/calendar imports work.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"

STUB = r"""#!/usr/bin/env bash
# Stub darwin-fetch: resolves paths for daily cross-section types only and
# simulates fetch outcomes driven by STUB_EXIT / STUB_ROWS / STUB_STATUS.
# The resolve-paths TSV mirrors the real contract: data_rel, manifest_rel,
# date_key, filename, datex, resolved date.
set -u
MODE=""; DATE=""; ROOT="."; SYMBOL=""; ITEMS=0; UNITS=0; START_D=""; END_D=""; OW=0; SLEEP=""
while [ $# -gt 0 ]; do
  case "$1" in
    --resolve-paths) MODE="paths" ;;
    --date) DATE="$2" ;;
    --root) ROOT="$2" ;;
    --symbol) SYMBOL="$2" ;;
    --start-date) START_D="$2" ;;
    --end-date) END_D="$2" ;;
    --items-stdin) ITEMS=1 ;;
    --units-stdin) UNITS=1 ;;
    --overwrite) OW=1 ;;
    --sleep) SLEEP="$2" ;;
    --fetch-batch) MODE="batch" ;;
  esac
  shift
done
if [ "$MODE" = "batch" ]; then
  # --fetch-batch protocol: id<TAB>type<TAB>date<TAB>symbol in,
  # 10-field TSV out (one line per unit). Counts as ONE process for the
  # "one process per date" assertion.
  mkdir -p "$ROOT"
  mkdir -p "$ROOT"
  echo "batch ${ROOT}" >> "$ROOT/.stub_batches"
  while IFS='|' read -r __id __type __date __sym __start __end; do
    [ -n "$__id" ] || continue
    if [ -n "$__start" ]; then
      __d="${__start//-/}_${__end//-/}"
    else
      __d="${__date//-/}"
    fi
    __rel="data/raw/baostock/${__type}/${__d}/${__id}.parquet"
    mkdir -p "$ROOT/$(dirname "$__rel")"
    printf '{"schema_version": "1", "status": "success", "exit_code": 0, "rows": 5, "params": {}, "data_hash": "sha256:stub-%s", "error": ""}\n' \
      "$__id" > "$ROOT/$__rel.meta.json"
    printf '%s|0|%s|%s.meta.json|%s|%s|5|2026-12-04T10:00:00+00:00|2026-12-04T10:00:01+00:00|\n' \
      "$__id" "$__rel" "$__rel" "$__d" "$__id"
  done
  exit 0
fi

RESOLVED_DATE="$DATE"
if [ -z "$DATE" ]; then
  # The real python tier defaults --date to the last trading day of the
  # type's exchange.
  RESOLVED_DATE="2026-12-04"
fi
DATE_C="${RESOLVED_DATE//-/}"
# hist units carry a range: the path contract is start_date_c_end_date_c.
if [ -n "$START_D" ] && [ -n "$END_D" ]; then
  DATE_C="${START_D//-/}_${END_D//-/}"
fi
# hist units carry a range: the path contract is start_date_c_end_date_c.
if [ -n "$START_D" ] && [ -n "$END_D" ]; then
  DATE_C="${START_D//-/}_${END_D//-/}"
fi
# Loop units are named by their symbol (filename={symbol}); cross-section units
# by the date. The batch pre-filter reads this back, so the stub must mirror it.
FILENAME="${SYMBOL:-$DATE_C}"
DATA_REL="data/raw/baostock/stock_daily/${DATE_C}/${FILENAME}.parquet"
MANIFEST_REL="${DATA_REL}.meta.json"
if [ "$MODE" = "paths" ]; then
  # Optional audit trail of resolve calls (prefilter batching tests).
  if [ "${STUB_LOG_PATHS:-0}" = "1" ]; then
    echo "paths ${SYMBOL:-}" >> "$ROOT/.stub_path_calls"
  fi
  # --units-stdin: one `date<TAB>item` row per unit, 8 columns out.
  if [ "$UNITS" = "1" ]; then
    if [ "${STUB_LOG_PATHS:-0}" = "1" ]; then
      echo "paths-units" >> "$ROOT/.stub_path_calls"
    fi
    while IFS= read -r urow; do
      [ -n "$urow" ] || continue
      ud="${urow%%$'\t'*}"
      uit="${urow#*$'\t'}"
      # Echo the date column verbatim (empty for hist ranges). The real CLI
      # does too, so the shell can match input/output row by row.
      __dc="${ud//-/}"
      [ -n "$__dc" ] || __dc="$DATE_C"
      __fn="${uit:-$__dc}"
      printf '%s|%s|%s|%s|%s|%s|%s|%s\n' "$ud" "$uit" \
        "data/raw/baostock/stock_daily/${__dc}/${__fn}.parquet" \
        "data/raw/baostock/stock_daily/${__dc}/${__fn}.parquet.meta.json" \
        "$__dc" "$__fn" "${STUB_DATEX:-2026-12-04}" "$ud"
    done
    exit 0
  fi
  # --items-stdin: one line per item, item first (the shell batch helper).
  if [ "$ITEMS" = "1" ]; then
    while IFS= read -r item; do
      [ -n "$item" ] || continue
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$item" \
        "data/raw/baostock/stock_daily/${DATE_C}/${item}.parquet" \
        "data/raw/baostock/stock_daily/${DATE_C}/${item}.parquet.meta.json" \
        "$DATE_C" "$item" "${STUB_DATEX:-2026-12-04}" "$RESOLVED_DATE"
    done
    exit 0
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$DATA_REL" "$MANIFEST_REL" "$DATE_C" "$FILENAME" \
    "${STUB_DATEX:-2026-12-04}" "$RESOLVED_DATE"
  exit 0
fi
# fetch mode: count invocations, then honor the protocol
mkdir -p "$ROOT"
echo "fetch ${DATE_C} ${SYMBOL}" >> "$ROOT/.stub_calls"
if [ -n "$SLEEP" ]; then echo "$SLEEP" >> "$ROOT/.stub_sleep"; fi
if [ "$OW" = "1" ]; then echo "ow ${DATE_C}" >> "$ROOT/.stub_ow"; fi
if [ "${STUB_LOG_ENV:-0}" = "1" ]; then
  echo "proxy=${HTTPS_PROXY:-}" >> "$ROOT/.stub_env"
fi
echo "${DFX_DATEX:-none}" >> "$ROOT/.stub_datex"
if [ "${STUB_EXIT:-0}" = "130" ]; then exit 130; fi
if [ "${STUB_EXIT:-0}" = "6" ]; then exit 6; fi  # parquet existed: manifest untouched
if [ "${STUB_EXIT:-0}" = "2" ]; then echo "stub config error" >&2; exit 2; fi
mkdir -p "$ROOT/$(dirname "$MANIFEST_REL")"
printf '{"schema_version": "1", "status": "%s", "exit_code": %s, "rows": %s, "params": {"source": "baostock", "type": "stock_daily", "date": "%s"}, "data_hash": "sha256:stub", "error": ""}\n' \
  "${STUB_STATUS:-success}" "${STUB_EXIT:-0}" "${STUB_ROWS:-5}" "$RESOLVED_DATE" \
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
    # Isolate runtime scratch (logs + temp) under this test's own run/ tree.
    e["DFX_RUN_DIR"] = (tmp_path / "run").as_posix()
    e["DARWIN_FETCHER_BIN"] = stub_bin.as_posix()
    e["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
    # These tests drive a stub CLI, so the resident worker (which runs the real
    # darwin-fetch inside the python process) stays off -- see run(): it adds
    # --no-worker to every fetch_batch invocation unless a test asks for it.
    return e


def run(
    script: Path, *args: str, env: dict, cwd: Path | None = None, worker: bool = False,
    sleep_sec: str | None = ""
) -> subprocess.CompletedProcess:
    """Run a script; fetch_batch gets --no-worker unless the test wants one.

    The stub CLI and the resident worker are mutually exclusive (the worker runs
    the real darwin-fetch inside python), so worker mode is opt-in here instead
    of on by default. No env backdoor: the flag is part of the real interface.
    """
    argv = ["bash", script.as_posix(), *args]
    if script.name == "fetch_batch.sh":
        if not worker and "--no-worker" not in args:
            argv.append("--no-worker")
        # These tests drive a stub and must not inherit the source's real
        # rate_limit.interval as a 6 s sleep between units.
        if "--sleep" not in args and sleep_sec is not None:
            argv.extend(("--sleep", "0"))
    return subprocess.run(
        argv, env=env, cwd=str(cwd or REPO), capture_output=True, text=True, timeout=180,
    )


def run_bash_inline(snippet: str, env: dict, libs: tuple[str, ...] = ("common.sh", "done.sh")) -> subprocess.CompletedProcess:
    """Source the requested libs, then run the snippet."""
    sources = " ".join(f'. "{SCRIPTS / "lib" / name}";' for name in libs)
    full = (
        f'export DARWIN_FETCHER_PYTHON="{Path(sys.executable).as_posix()}"; '
        f'{sources} {snippet}'
    )
    return subprocess.run(
        ["bash", "-c", full], env=env, capture_output=True, text=True, timeout=120,
    )


class TestSyntax:
    @pytest.mark.parametrize("script", [
        "lib/common.sh", "lib/done.sh", "lib/batch.sh", "lib/worker.sh",
        "fetch_wrapper.sh", "fetch_batch.sh", "utils/slice_hist.sh",
        "utils/rotate_logs.sh", "utils/repair_fetch.sh",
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

    def test_record_and_manifest_field_read_via_jq(self, tmp_path, env):
        """JSON field reads use dsh::json::get (jq) and keep the same output."""
        rec = tmp_path / "done.u.json"
        rec.write_text(json.dumps({"rows": 7, "active": True, "empty": ""}), encoding="utf-8")
        e = dict(env)
        r = run_bash_inline(
            'echo "rows=$(dfx::done::record_field ' + rec.as_posix() + ' rows)"; '
            'echo "active=$(dfx::done::record_field ' + rec.as_posix() + ' active)"; '
            'echo "missing=[$(dfx::done::record_field ' + rec.as_posix() + ' nope)]"; '
            'echo "nofile=[$(dfx::done::record_field ' + (tmp_path / "absent.json").as_posix() + ' rows)]"',
            e,
        )
        assert r.returncode == 0, r.stderr
        assert "rows=7" in r.stdout
        assert "active=true" in r.stdout
        assert "missing=[]" in r.stdout
        assert "nofile=[]" in r.stdout


    def test_done_lib_has_no_inline_python_field_reader(self):
        """Guard against reintroducing duplicated inline JSON readers."""
        text = (SCRIPTS / "lib" / "done.sh").read_text(encoding="utf-8")
        assert "dfx::py - \"$record\" \"$field\"" not in text
        assert "dfx::py - \"$manifest\" \"$field\"" not in text
        assert "dsh::json::get" in text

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

    def test_attempt_budget_shared_by_fail_and_empty(self, tmp_path, env):
        """fail. and empty. share one cumulative budget (3 attempts), then turn terminal."""
        base = tmp_path / "budget"
        base.mkdir()
        script = (
            'now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; '
            f'base="{base.as_posix()}"; '
            'for spec in "empty. 0" "fail. 1" "empty. 0"; do '
            '  set -- $spec; '
            '  dfx::done::write "$base" U "$1" fetch s t m.json m.json '
            '    "$2" "$now" "$now" "[]" "" 0 1 >/dev/null; '
            '  a="$(dfx::done::record_field "$base/$1"U.json attempts)"; '
            '  dfx::done::is_processed "$base" U; g=$?; '
            '  dfx::done::is_processed_fast "$base" U; f=$?; '
            '  echo "$1 attempts=$a gate=$g fast=$f"; '
            'done'
        )
        r = run_bash_inline(script, env)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "empty. attempts=1 gate=1 fast=1",
            "fail. attempts=2 gate=1 fast=1",
            "empty. attempts=3 gate=0 fast=0",
        ]

    def test_attempt_budget_is_cumulative_and_overwrite_resets(self, tmp_path, env):
        """Attempts accumulate across UTC days; only explicit --overwrite resets."""
        import datetime as _dt

        today = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
        old_base = tmp_path / "old"
        fresh_base = tmp_path / "fresh"
        old_base.mkdir(); fresh_base.mkdir()
        (old_base / "empty.U.json").write_text(
            json.dumps({"finished_at_utc": "2020-01-01T00:00:00Z", "attempts": 9}),
            encoding="utf-8",
        )
        (old_base / "fail.V.json").write_text(
            json.dumps({"finished_at_utc": "2020-01-01T00:00:00Z", "attempts": 9}),
            encoding="utf-8",
        )
        # An old fail. with budget left still inherits its count on a new day.
        (old_base / "fail.W.json").write_text(
            json.dumps({"finished_at_utc": "2020-01-01T00:00:00Z", "attempts": 2}),
            encoding="utf-8",
        )
        script = (
            f'old="{old_base.as_posix()}"; fresh="{fresh_base.as_posix()}"; '
            f'now="{today}T00:00:00Z"; '
            'dfx::done::is_processed "$old" U; echo "old_empty=$?"; '
            'dfx::done::is_processed "$old" V; echo "old_fail=$?"; '
            'dfx::done::is_processed "$old" W; echo "old_budget_left=$?"; '
            'dfx::done::write "$old" W "fail." fetch s t m.json m.json '
            '  1 "$now" "$now" "[]" "" 0 1 >/dev/null; '
            'echo "cross_day=$(dfx::done::record_field "$old/fail.W.json" attempts)"; '
            'dfx::done::is_processed "$old" W; echo "cross_day_gate=$?"; '
            'dfx::done::write "$fresh" W "fail." fetch s t m.json m.json '
            '  1 "$now" "$now" "[]" "" 0 1 >/dev/null; '
            'dfx::done::write "$fresh" W "fail." fetch s t m.json m.json '
            '  1 "$now" "$now" "[]" "" 0 1 >/dev/null; '
            'echo "two=$(dfx::done::record_field "$fresh/fail.W.json" attempts)"; '
            'dfx::done::clear "$fresh" W; '
            'dfx::done::write "$fresh" W "fail." fetch s t m.json m.json '
            '  1 "$now" "$now" "[]" "" 0 1 >/dev/null; '
            'echo "overwrite=$(dfx::done::record_field "$fresh/fail.W.json" attempts)"; '
            'DFX_REPLAY_ATTEMPTS=2 dfx::done::write "$fresh" W "fail." fetch s t '
            '  m.json m.json 1 "$now" "$now" "[]" "" 0 1 >/dev/null; '
            'echo "replay=$(dfx::done::record_field "$fresh/fail.W.json" attempts)"'
        )
        r = run_bash_inline(script, env)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "old_empty=0", "old_fail=0", "old_budget_left=1",
            "cross_day=3", "cross_day_gate=0", "two=2", "overwrite=1", "replay=3",
        ]

    def test_exit6_empty_backfill_consumes_attempt(self, tmp_path, env):
        """python exit 6 (data file exists) backfills from the manifest; an
        empty. backfill must consume an attempt, or the same record is
        rewritten forever (same stamps, same attempts) and never terminates.
        A done. backfill is terminal at the next gate and must not consume."""
        base = tmp_path / "bf"
        base.mkdir()
        manifest = tmp_path / "m.json"
        manifest.write_text(json.dumps({"status": "empty", "rows": 0}), encoding="utf-8")
        manifest_done = tmp_path / "md.json"
        manifest_done.write_text(
            json.dumps({"status": "success", "rows": 5}), encoding="utf-8"
        )
        script = (
            f'base="{base.as_posix()}"; m="{manifest.as_posix()}"; '
            f'md="{manifest_done.as_posix()}"; '
            'now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; '
            'dfx::done::commit_unit R baostock stock_hist_5m U "$base" U m "$m" '
            '  "" 0 "$now" "$now" "[]" 0 >/dev/null; '
            'a1="$(dfx::done::record_field "$base/empty.U.json" attempts)"; '
            'dfx::done::commit_unit R baostock stock_hist_5m U "$base" U m "$m" '
            '  "" 6 "$now" "$now" "[]" 0 >/dev/null; '
            'a2="$(dfx::done::record_field "$base/empty.U.json" attempts)"; '
            'rb="$(dfx::done::record_field "$base/empty.U.json" rebuilt)"; '
            'dfx::done::commit_unit R baostock stock_hist_5m V "$base" V md "$md" '
            '  "" 6 "$now" "$now" "[]" 0 >/dev/null; '
            'ad="$(dfx::done::record_field "$base/done.V.json" attempts)"; '
            'echo "a1=$a1 a2=$a2 rebuilt=$rb done_attempts=$ad"'
        )
        r = run_bash_inline(script, env, libs=("common.sh", "done.sh", "events.sh"))
        assert r.returncode == 0, r.stderr
        assert "a1=1 a2=2 rebuilt=true done_attempts=0" in r.stdout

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
        assert "fail=1" in r.stdout  # an older fail. stays retriable while budget remains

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
            'print(d["rows"], d["status"], d["stage"], d["exit_code"], "data_hash" in d, "manifest_path" in d, d["cmd"], repr(d["data_path"]), d["data_hash"])\n'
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
        assert lines[-1] == "42 success fetch 0 True True [] '' x"

    def test_done_invalidated_by_hash_drift(self, tmp_path, env):
        root = tmp_path / "root"
        manifest = root / "data/raw/baostock/stock_daily/20261127/20261127.parquet.meta.json"
        manifest.parent.mkdir(parents=True)
        data_rel = "data/raw/baostock/stock_daily/20261127/20261127.parquet"
        manifest.write_text(
            json.dumps({"status": "success", "rows": 5, "data_hash": "sha256:old"}),
            encoding="utf-8",
        )
        base = dfx_base = root / "data/done/fetch/baostock/stock_daily/20261127"
        r = run_bash_inline(
            'dfx::done::write {base} 20261127 "done." fetch baostock stock_daily '
            '"{mrel}" "{mabs}" 0 "S" "F" "[]" "{drel}" >/dev/null'
            .format(base=base.as_posix(),
                    mrel=data_rel + ".meta.json", mabs=manifest.as_posix(),
                    drel=data_rel),
            env,
        )
        assert r.returncode == 0, r.stderr
        record = json.loads((base / "done.20261127.json").read_text(encoding="utf-8"))
        assert record["data_hash"] == "sha256:old"
        manifest.write_text(
            json.dumps({"status": "success", "rows": 5, "data_hash": "sha256:new"}),
            encoding="utf-8",
        )
        r = run_bash_inline(
            'dfx::done::is_processed {base} 20261127 {mabs}; echo "rc=$?"'
            .format(base=base.as_posix(), mabs=manifest.as_posix()),
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "rc=1" in r.stdout  # drifted data must be re-fetched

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

    def test_clear_normalizes_native_windows_done_dir(self, tmp_path, env):
        """Native backslash DONE_DIR must not break checkpoint deletion.

        dump_config.py exports Windows-native paths; mixed paths trip host
        deletion guards, which used to make --overwrite silently keep the old
        empty./fail. record and inherit its cumulative attempts.
        """
        root = tmp_path / "root"
        native_done_dir = str(root / "data" / "done" / "fetch")
        r = run_bash_inline(
            f'export DFX_DONE_DIR="{native_done_dir}"; '
            f'dfx::done::base_path {root.as_posix()} s t 20261127',
            env,
        )
        assert r.returncode == 0 and "\\" not in r.stdout, r.stderr + r.stdout
        base = r.stdout.strip()
        r = run_bash_inline(
            f'base="{base}"; '
            'dfx::done::write "$base" u "empty." fetch s t m.json m.json 0 S F >/dev/null; '
            'dfx::done::clear "$base" || { echo "CLEAR-FAIL"; exit 1; }; '
            'echo "left=$(ls "$base" 2>/dev/null | wc -l)"',
            env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert r.stdout.strip() == "left=0"


class TestWrapper:
    WRAPPER = SCRIPTS / "fetch_wrapper.sh"

    @staticmethod
    def wrapper_args(root: Path, date: str, extra: list[str] | None = None) -> list[str]:
        return [
            "--source", "baostock", "--type", "stock_daily",
            "--date", date, "--root", root.as_posix(),
        ] + (extra or [])

    def test_busy_unit_lock_skips_without_writing(self, tmp_path, stub_bin, env):
        """Another process owns the unit: exit 8, nothing recorded, no fetch."""
        root = tmp_path / "root"; root.mkdir()
        locker = tmp_path / "lock_busy.sh"
        locker.write_text("#!/usr/bin/env bash\nexit 7\n", encoding="utf-8", newline="\n")
        locker.chmod(0o755)
        env["DFX_LOCK_ACQUIRE"] = locker.as_posix()
        r = run(self.WRAPPER, "--debug", *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 8, r.stderr + r.stdout
        assert "WRAPPER_RESULT\t8\tprocessed\tbaostock/stock_daily@2026-11-27" in r.stdout
        assert "LOCKED baostock/stock_daily@2026-11-27" in r.stderr
        # Neither the fetch nor a checkpoint happened.
        assert not (root / ".stub_calls").exists()
        assert not (root / "data/done").exists()

    def test_acquired_lock_runs_the_unit(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        locker = tmp_path / "lock_ok.sh"
        # The lock name must be the unit's identity, so two processes agree.
        locker.write_text(
            "#!/usr/bin/env bash\nprintf '%s\\n' \"$1\" >> \"$LOCK_LOG\"\nexit 0\n",
            encoding="utf-8", newline="\n",
        )
        locker.chmod(0o755)
        names = tmp_path / "names.txt"
        env["DFX_LOCK_ACQUIRE"] = locker.as_posix()
        env["LOCK_LOG"] = names.as_posix()
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone." in r.stdout
        assert names.read_text(encoding="utf-8").strip() == (
            "baostock.stock_daily.20261127.20261127"
        )

    def test_unavailable_lock_degrades_to_unlocked(self, tmp_path, stub_bin, env):
        """No flock (Git Bash): warn and fetch, never fail the unit."""
        root = tmp_path / "root"; root.mkdir()
        locker = tmp_path / "lock_meta.sh"
        locker.write_text("#!/usr/bin/env bash\nexit 3\n", encoding="utf-8", newline="\n")
        locker.chmod(0o755)
        env["DFX_LOCK_ACQUIRE"] = locker.as_posix()
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "LOCK baostock/stock_daily@2026-11-27: unavailable" in r.stderr
        assert "WRAPPER_RESULT\t0\tdone." in r.stdout

    def test_date_plus_symbol_is_legal_for_single_type(self, tmp_path, stub_bin, env):
        # D27: single types (stock_index_single) require cli_args=[date, symbol];
        # the wrapper must not log a false "mutually exclusive" ERROR.
        root = tmp_path / "root"; root.mkdir()
        env["STUB_ROWS"] = "1"
        r = run(
            self.WRAPPER,
            "--source", "tushare", "--type", "stock_index_single",
            "--date", "2026-12-02", "--symbol", "000300.SH",
            "--root", root.as_posix(), env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "mutually exclusive" not in r.stderr
        assert "WRAPPER_RESULT\t0\tdone." in r.stdout

    def test_date_plus_start_date_is_rejected(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.WRAPPER,
            "--source", "tushare", "--type", "stock_daily",
            "--date", "2026-12-02", "--start-date", "2026-12-01",
            "--root", root.as_posix(), env=env,
        )
        assert "--date and --start-date/--end-date are mutually exclusive" in r.stderr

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
        assert record["cmd"][0] == "scripts/fetch_wrapper.sh"
        assert record["cmd"][1:5] == ["--source", "baostock", "--type", "stock_daily"]
        assert record["data_path"] == "data/raw/baostock/stock_daily/20261127/20261127.parquet"
        assert record["manifest_path"].endswith(".meta.json")
        assert record["data_hash"] == "sha256:stub"
        assert record["rebuilt"] is False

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

    def test_retry_budget_caps_wrapper_and_overwrite_resets(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_ROWS"] = "0"; env["STUB_STATUS"] = "empty"
        args = self.wrapper_args(root, "2026-11-27")
        codes = [run(self.WRAPPER, *args, env=env).returncode for _ in range(4)]
        assert codes == [0, 0, 0, 6]
        record = root / "data/done/fetch/baostock/stock_daily/20261127/empty.20261127.json"
        assert json.loads(record.read_text(encoding="utf-8"))["attempts"] == 3
        assert run(self.WRAPPER, *args, "--overwrite", env=env).returncode == 0
        assert json.loads(record.read_text(encoding="utf-8"))["attempts"] == 1

    def test_retry_forces_data_overwrite(self, tmp_path, stub_bin, env):
        """A retry past a stale empty. checkpoint must carry --overwrite.

        python raises ExistsError (exit 6) when the 0-row data file already
        exists, which would rewrite the same empty. record forever without
        consuming the attempt budget -- the D22 same-day retry would never
        re-query the source at all.
        """
        root = tmp_path / "root"; root.mkdir()
        env["STUB_ROWS"] = "0"; env["STUB_STATUS"] = "empty"
        args = self.wrapper_args(root, "2026-11-27")
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        record = root / "data/done/fetch/baostock/stock_daily/20261127/empty.20261127.json"
        assert json.loads(record.read_text(encoding="utf-8"))["attempts"] == 1
        # Simulate the production state: the 0-row parquet from the first
        # fetch exists, so a plain re-run would hit python's exists gate.
        (root / "data/raw/baostock/stock_daily/20261127/20261127.parquet").touch()
        assert not (root / ".stub_ow").exists()
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        # The retry really re-downloaded (overwrite injected, budget consumed).
        assert (root / ".stub_ow").read_text(encoding="utf-8").splitlines() == ["ow 20261127"]
        assert json.loads(record.read_text(encoding="utf-8"))["attempts"] == 2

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
        r = run(self.WRAPPER, "--debug", *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "BACKFILL" in r.stderr
        done = root / "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"
        rebuilt_record = json.loads(done.read_text(encoding="utf-8"))
        assert rebuilt_record["rows"] == 99
        assert rebuilt_record["rebuilt"] is True
        assert rebuilt_record["cmd"] == []

    def test_dry_run_writes_no_checkpoint(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27", ["--dry-run"]), env=env)
        assert r.returncode == 0
        assert not (root / "data/done").exists()

    def test_wrapper_adopts_resolved_date_when_date_omitted(self, tmp_path, stub_bin, env):
        # The python tier defaults --date to the last trading day. The wrapper
        # must adopt that day so the unit tag, the fetch invocation and the
        # checkpoint all refer to the same day.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.WRAPPER,
            "--source", "baostock", "--type", "stock_daily",
            "--root", root.as_posix(), env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\tbaostock/stock_daily@2026-12-04" in r.stdout
        done = root / "data/done/fetch/baostock/stock_daily/20261204/done.20261204.json"
        assert done.is_file()
        # The fetch invocation carried the adopted date, not an empty one.
        assert (root / ".stub_calls").read_text(encoding="utf-8").strip() == "fetch 20261204"

    def test_wrapper_pins_run_day_for_the_fetch_process(self, tmp_path, stub_bin, env):
        # The resolve-paths process and the fetch process are separate; the
        # wrapper hands the run day over so a run straddling local midnight
        # still writes into a single {datex_c} directory.
        root = tmp_path / "root"; root.mkdir()
        env["STUB_DATEX"] = "2026-01-02"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert (root / ".stub_datex").read_text(encoding="utf-8").strip() == "2026-01-02"

class TestEvents:
    """D25: events are emitted only after a done. checkpoint is written."""

    WRAPPER = SCRIPTS / "fetch_wrapper.sh"

    @staticmethod
    def wrapper_args(root: Path, date: str, extra: list[str] | None = None) -> list[str]:
        return [
            "--source", "baostock", "--type", "stock_daily",
            "--date", date, "--root", root.as_posix(),
        ] + (extra or [])

    @staticmethod
    def pending_events(queue_dir: Path) -> list[dict]:
        pending = queue_dir / "pending"
        if not pending.is_dir():
            return []
        return [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(pending.glob("*.json"))
        ]

    def test_success_emits_one_event(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        queue_dir = tmp_path / "queue"
        env["DFX_EVENT_QUEUE_DIR"] = queue_dir.as_posix()
        env["STUB_ROWS"] = "7"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        events = self.pending_events(queue_dir)
        assert len(events) == 1
        e = events[0]
        assert e["task_id"] == "baostock/stock_daily@2026-11-27"
        assert e["event_kind"] == "fetch"
        assert e["source"] == "baostock" and e["type"] == "stock_daily"
        assert e["date_key"] == "20261127" and e["filename"] == "20261127"
        assert e["data_hash"] == "sha256:stub" and e["rows"] == 7
        assert e["data_path"] == "data/raw/baostock/stock_daily/20261127/20261127.parquet"
        assert e["manifest_path"].endswith(".meta.json")
        assert e["finished_at"] and e["emitted_at"]

    def test_backfill_emits_backfill_event(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        queue_dir = tmp_path / "queue"
        env["DFX_EVENT_QUEUE_DIR"] = queue_dir.as_posix()
        manifest_dir = root / "data/raw/baostock/stock_daily/20261127"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "20261127.parquet.meta.json").write_text(
            json.dumps({"status": "success", "rows": 99}), encoding="utf-8"
        )
        env["STUB_EXIT"] = "6"
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        events = self.pending_events(queue_dir)
        assert len(events) == 1 and events[0]["event_kind"] == "backfill"
        assert events[0]["rows"] == 99

    @pytest.mark.parametrize(
        "stub_exit,stub_rows,stub_status,extra",
        [
            ("0", "0", "empty", []),       # empty.
            ("1", "0", "failed", []),      # fail.
            ("5", "0", "skipped", []),     # skip.
            ("130", "0", "success", []),   # interrupted: no record
            ("0", "5", "success", ["--dry-run"]),  # dry-run: no checkpoint
        ],
    )
    def test_non_done_scenarios_emit_nothing(
        self, tmp_path, stub_bin, env, stub_exit, stub_rows, stub_status, extra
    ):
        root = tmp_path / "root"; root.mkdir()
        queue_dir = tmp_path / "queue"
        env["DFX_EVENT_QUEUE_DIR"] = queue_dir.as_posix()
        env["STUB_EXIT"] = stub_exit
        env["STUB_ROWS"] = stub_rows
        env["STUB_STATUS"] = stub_status
        run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27", extra), env=env)
        assert self.pending_events(queue_dir) == []

    def test_processed_short_circuit_emits_nothing(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        queue_dir = tmp_path / "queue"
        env["DFX_EVENT_QUEUE_DIR"] = queue_dir.as_posix()
        args = self.wrapper_args(root, "2026-11-27")
        assert run(self.WRAPPER, *args, env=env).returncode == 0
        r = run(self.WRAPPER, *args, env=env)  # second pass -> exit 6 processed
        assert r.returncode == 6
        # only the first pass (a normal done) produced an event
        assert len(self.pending_events(queue_dir)) == 1
        assert self.pending_events(queue_dir)[0]["event_kind"] == "fetch"

    def test_disabled_queue_is_noop(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env.pop("DFX_EVENT_QUEUE_DIR", None)
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert not (tmp_path / "queue").exists()

    def test_unwritable_queue_does_not_fail_fetch(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        # A regular file cannot host the queue directories: push must warn only.
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        env["DFX_EVENT_QUEUE_DIR"] = blocker.as_posix()
        r = run(self.WRAPPER, *self.wrapper_args(root, "2026-11-27"), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone." in r.stdout
        assert "event: cannot init queue" in r.stderr


class TestBatch:
    BATCH = SCRIPTS / "fetch_batch.sh"

    def test_prefilter_batches_resolve_and_wrappers_resolve_each_unit(self, tmp_path, stub_bin, env):
        """Prefilter resolves the item list once; without a worker each unit resolves itself."""
        root = tmp_path / "root"; root.mkdir()
        env["STUB_LOG_PATHS"] = "1"
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB,CCC",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        calls = [c.strip() for c in (root / ".stub_path_calls").read_text(encoding="utf-8").splitlines()]
        # One batched units-stdin resolve for prefilter, then one resolve per
        # unit (the worker path replaces these with in-process requests).
        assert calls[:2] == ["paths", "paths-units"], calls
        assert sorted(calls[2:]) == ["paths AAA", "paths BBB", "paths CCC"], calls
        assert (root / ".stub_calls").read_text(encoding="utf-8").count("fetch") == 3

    def test_prefilter_skips_finished_symbols(self, tmp_path, stub_bin, env):
        """A symbol whose checkpoint is terminal never reaches the wrapper."""
        root = tmp_path / "root"; root.mkdir()
        base = root / "data/done/fetch/baostock/stock_index_single/20261204"
        base.mkdir(parents=True)
        (base / "done.AAA.json").write_text("{}", encoding="utf-8")
        r = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 1, calls
        assert "BBB" in calls[0]
        assert "PREFILTER baostock/stock_index_single total=2 done=1 pending=1" in r.stderr
        assert "PREFILTER skipped=1 unit(s)" in r.stderr
        # The finished symbol never reached the wrapper's own gate.
        assert "SKIP baostock/stock_index_single@2026-12-04@AAA" not in r.stderr

    def test_no_prefilter_runs_every_symbol(self, tmp_path, stub_bin, env):
        """--no-prefilter restores the old behaviour (wrapper decides)."""
        root = tmp_path / "root"; root.mkdir()
        base = root / "data/done/fetch/baostock/stock_index_single/20261204"
        base.mkdir(parents=True)
        (base / "done.AAA.json").write_text("{}", encoding="utf-8")
        r = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB",
            "--root", root.as_posix(), "--no-clean", "--no-prefilter", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        # Without the pre-filter the wrapper still skips AAA (exit 6, counted
        # as skip=) -- same outcome, but the unit paid a full wrapper process.
        assert "SUMMARY source=baostock total=2 done=1 empty=0 skip=1" in r.stderr
        calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 1, calls
        assert "PREFILTER" not in r.stderr

    def test_prefilter_skips_done_and_skip_but_keeps_empty_and_fail(self, tmp_path, stub_bin, env):
        """Finished units short-circuit locally; empty./fail. keep their wrapper budget."""
        root = tmp_path / "root"; root.mkdir()
        env["STUB_LOG_PATHS"] = "1"
        dates = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
        base = root / "data/done/fetch/baostock/stock_daily"
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for d, prefix in [
            ("20261201", "done."), ("20261202", "skip."),
            ("20261203", "empty."), ("20261204", "fail."),
        ]:
            p = base / d
            p.mkdir(parents=True)
            # empty./fail. stay retriable (attempts=1, today UTC) so their
            # wrapper budget is exercised, not the wrapper's terminal gate.
            body = "{}" if prefix in ("done.", "skip.") else json.dumps(
                {"attempts": 1, "finished_at_utc": today_utc + "T00:00:00+00:00"}
            )
            (p / f"{prefix}{d}.json").write_text(body, encoding="utf-8")
        r = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_daily",
            "--date", ",".join(dates), "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        # One batched resolve for the whole plane, not one Python per date.
        paths = (root / ".stub_path_calls").read_text(encoding="utf-8").splitlines()
        assert paths.count("paths-units") == 1, paths
        calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 3, calls
        assert any("20261203" in c for c in calls), calls  # empty. reached wrapper
        assert any("20261204" in c for c in calls), calls  # fail. reached wrapper
        assert any("20261207" in c for c in calls), calls  # no record
        assert "PREFILTER baostock/stock_daily total=5 done=2 pending=3" in r.stderr
        assert "SUMMARY source=baostock total=3" in r.stderr
        assert "prefilter=2" in r.stderr
        assert "PREFILTER skipped=2 unit(s)" in r.stderr

    def test_prefilter_unified_over_dates_and_symbols(self, tmp_path, stub_bin, env):
        """single rows resolve date × symbol in ONE python call and short-circuit both dimensions."""
        root = tmp_path / "root"; root.mkdir()
        env["STUB_LOG_PATHS"] = "1"
        base = root / "data/done/fetch/baostock/stock_index_single"
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for d, name, body in [
            ("20261201", "done.AAA.json", "{}"),
            ("20261201", "skip.BBB.json", "{}"),
            ("20261201", "done.CCC.json", "{}"),
            ("20261204", "done.AAA.json", "{}"),
            ("20261204", "empty.BBB.json", json.dumps(
                {"attempts": 1, "finished_at_utc": today_utc + "T00:00:00+00:00"}
            )),
        ]:
            p = base / d
            p.mkdir(parents=True, exist_ok=True)
            (p / name).write_text(body, encoding="utf-8")
        r = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-01,2026-12-04", "--symbols", "AAA,BBB,CCC",
            "--no-skip-non-trading-day", "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        # One resolve for 2 dates × 3 symbols (old design paid 2 python starts).
        paths = (root / ".stub_path_calls").read_text(encoding="utf-8").splitlines()
        assert paths.count("paths-units") == 1, paths
        calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2, calls
        assert all("20261204" in c for c in calls), calls
        assert any("BBB" in c for c in calls) and any("CCC" in c for c in calls), calls
        assert "PREFILTER baostock/stock_index_single total=6 done=4 pending=2" in r.stderr
        assert "SUMMARY source=baostock total=2" in r.stderr
        assert "prefilter=4" in r.stderr

    def test_no_prefilter_and_overwrite_run_every_date(self, tmp_path, stub_bin, env):
        """Both strict paths disable the short-circuit (wrapper still owns checkpoints)."""
        dates = ["2026-12-01", "2026-12-02"]
        for idx, extra in enumerate([["--no-prefilter"], ["--overwrite"]]):
            root = tmp_path / f"root{idx}"; root.mkdir()
            base = root / "data/done/fetch/baostock/stock_daily/20261201"
            base.mkdir(parents=True)
            (base / "done.20261201.json").write_text("{}", encoding="utf-8")
            r = run(
                self.BATCH, "--debug", "--source", "baostock", "--types", "stock_daily",
                "--date", ",".join(dates), "--root", root.as_posix(), "--no-clean",
                *extra, env=env,
            )
            assert r.returncode == 0, r.stderr + r.stdout
            calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
            assert "PREFILTER skipped=" not in r.stderr
            assert "SUMMARY source=baostock total=2" in r.stderr
            if extra == ["--no-prefilter"]:
                # Wrapper still short-circuits 12-01 with exit 6; no fetch.
                assert len(calls) == 1, calls
                assert "done=1 empty=0 skip=1" in r.stderr
            else:
                # --overwrite clears the checkpoint before each unit.
                assert len(calls) == 2, calls
                assert "done=2 empty=0 skip=0" in r.stderr

    def test_sleep_is_forwarded_to_python_only_when_explicit(self, tmp_path, stub_bin, env):
        """Pacing belongs to python: batch forwards --sleep, never sleeps itself."""
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_hist",
            "--date", "2026-11-27", "--symbols", "AAA", "--sleep", "0.25",
            "--root", root.as_posix(), env=env, sleep_sec=None,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert (root / ".stub_sleep").read_text(encoding="utf-8").splitlines() == ["0.25"]
        assert "SLEEP baostock/stock_hist" not in r.stderr

        # Without --sleep, python resolves rate_limit.interval from config.
        root2 = tmp_path / "root2"; root2.mkdir()
        r2 = run(
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_hist",
            "--date", "2026-11-27", "--symbols", "AAA",
            "--root", root2.as_posix(), env=env, sleep_sec=None,
        )
        assert r2.returncode == 0, r2.stderr + r2.stdout
        assert not (root2 / ".stub_sleep").exists()

    def test_sleep_between_units_and_validation(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB", "--sleep", "0.1",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=2 done=2" in r.stderr
        bad = run(
            self.BATCH, "--sleep", "abc", "--root", root.as_posix(), env=env,
        )
        assert bad.returncode == 2
        assert "--sleep needs seconds" in bad.stderr

    def test_max_failures_stops_the_rest_of_the_date(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "1"
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB,CCC",
            "--max-failures", "2", "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode != 0
        calls = (root / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2, calls
        assert "MAX-FAILURES baostock/stock_index_single@2026-12-04" in r.stderr

    def test_skip_non_trading_day(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        # 2026-11-28 is a Saturday.
        args = [
            self.BATCH, "--debug", "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-11-28", "--symbols", "AAA",
            "--root", root.as_posix(), "--no-clean",
        ]
        # Default on: a pinned non-trading date is skipped.
        skipped = run(*args, env=env)
        assert skipped.returncode == 0, skipped.stderr
        assert "SKIP-DATE baostock/stock_index_single@2026-11-28" in skipped.stderr
        assert not (root / ".stub_calls").exists(), "no unit should run"

        # --no-skip-non-trading-day opts out and reaches the wrapper.
        root2 = tmp_path / "root2"; root2.mkdir()
        ran = run(*args, "--no-skip-non-trading-day",
                  "--root", root2.as_posix(), env=env)
        assert ran.returncode == 0, ran.stderr
        assert (root2 / ".stub_calls").exists()

    def test_comex_maps_to_nyse_calendar(self, tmp_path, stub_bin, env):
        """gold_us_hist is hist-cat: the skip gate does not apply (its date is
        a range). The COMEX -> NYSE mapping is asserted at the config level in
        tests/unit/test_config.py (every matrix exchange must be a calendar
        darwin_calendar knows) and via the type timezone there."""
        # Smoke: the mapped exchange reaches the executor row.
        root = tmp_path / "root"; root.mkdir()
        ran = run(
            self.BATCH, "--debug", "--source", "yfinance", "--types", "gold_us_hist",
            "--date", "2026-12-24",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert ran.returncode == 0, ran.stderr
        assert (root / ".stub_calls").exists()

    def test_proxy_is_exported_to_the_fetch_tier(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_LOG_ENV"] = "1"
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA",
            "--proxy", "http://127.0.0.1:8118",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert (root / ".stub_env").read_text(encoding="utf-8").strip() == (
            "proxy=http://127.0.0.1:8118"
        )

    def test_worker_start_failure_falls_back_to_one_process_per_unit(
        self, tmp_path, stub_bin, env
    ):
        """A broken worker must not cost units: the wrapper path takes over."""
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_index_single",
            "--date", "2026-12-04", "--symbols", "AAA,BBB",
            "--root", root.as_posix(), "--no-clean",
            "--worker-handler", "no.such.module:handle",
            env=env, worker=True,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "WORKER start failed for baostock" in r.stderr
        assert "SUMMARY source=baostock total=2 done=2" in r.stderr
        assert len((root / ".stub_calls").read_text(encoding="utf-8").splitlines()) == 2

    def test_locked_units_are_skips_not_failures(self, tmp_path, stub_bin, env):
        """A concurrent run owning every unit must not fail the batch."""
        root = tmp_path / "root"; root.mkdir()
        locker = tmp_path / "lock_busy.sh"
        locker.write_text("#!/usr/bin/env bash\nexit 7\n", encoding="utf-8", newline="\n")
        locker.chmod(0o755)
        env["DFX_LOCK_ACQUIRE"] = locker.as_posix()
        r = run(
            self.BATCH, "--source", "baostock", "--types", "stock_daily",
            "--date", "2026-11-27", "--root", root.as_posix(), "--no-clean",
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=1 done=0 empty=0 skip=1 fail=0" in r.stderr
        assert not (root / ".stub_calls").exists(), "locked unit must not fetch"

    def test_month_expands_to_date_range(self, tmp_path, env):
        """--month YYYY-MM expands to the full month via dsh::datetime."""
        root = tmp_path / "root"; root.mkdir()
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--month", "2026-11", "--root", root.as_posix(),
                "--print-tasks", env=env)
        assert r.returncode == 0, r.stderr
        # first and last trading days of Nov 2026 (SSE)
        assert "2026-11-02" in r.stdout and "2026-11-30" in r.stdout

    def test_last_month_expands_to_previous_month(self, tmp_path, env):
        """--last-month resolves the previous calendar month, no system date -d."""
        root = tmp_path / "root"; root.mkdir()
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--last-month", "--root", root.as_posix(),
                "--print-tasks", env=env)
        assert r.returncode == 0, r.stderr
        assert "--month" not in r.stdout
        # 2026-12 now -> previous month 2026-11
        assert "2026-11-02" in r.stdout and "2026-11-30" in r.stdout

    def test_month_is_mutually_exclusive_with_date(self, tmp_path, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(self.BATCH, "--month", "2026-11", "--date", "2026-11-27",
                "--root", root.as_posix(), env=env)
        assert r.returncode != 0
        assert "mutually exclusive" in r.stderr.lower()

    def test_unknown_argument_still_rejected(self, tmp_path, env):
        """dsh::cli leaves unknown args in DSH_CLI_REMAINING; we must reject."""
        root = tmp_path / "root"; root.mkdir()
        r = run(self.BATCH, "--bogus-opt", "--root", root.as_posix(), env=env)
        assert r.returncode != 0
        assert "unknown argument" in r.stderr.lower()

    def test_batch_runs_units_and_aggregates(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        # 2026-11-27 is a Friday trading day, 28-29 weekend, 30 Monday.
        r = run(
            self.BATCH,
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-30",
            "--jobs", "2", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY total=2 done=2 empty=0 skip=0 fail=0 other=0" in r.stderr
        done_root = root / "data/done/fetch/baostock/stock_daily"
        assert (done_root / "20261127/done.20261127.json").is_file()
        assert (done_root / "20261130/done.20261130.json").is_file()

    def test_hist_range_is_one_unit_per_symbol(self, tmp_path, stub_bin, env):
        """hist: the range is the date dimension, not a per-session loop.

        2 symbols over 4 sessions used to be 8 units (and 8 files); the path
        contract is {start_date_c}_{end_date_c}/{symbol}, so it must be 2.
        """
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--debug",
            "--source", "baostock", "--types", "stock_hist",
            "--start-date", "2026-12-01", "--end-date", "2026-12-04",
            "--symbols", "600000.SH,000001.SZ",
            "--root", root.as_posix(), "--no-clean", env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=2 done=2" in r.stderr
        assert "PREFILTER baostock/stock_hist total=2 done=0 pending=2" in r.stderr
        base = root / "data/done/fetch/baostock/stock_hist/20261201_20261204"
        assert sorted(p.name for p in base.glob("done.*.json")) == [
            "done.000001.SZ.json", "done.600000.SH.json"
        ]

    def test_hist_respects_the_row_exchange_for_the_range_default(self, tmp_path, stub_bin, env):
        """No --end: hist takes each market's own previous session as the end."""
        root = tmp_path / "root"; root.mkdir()
        env["DFX_DATEX"] = "2026-10-05"          # CN holiday, US open
        r = run(
            self.BATCH,
            "--source", "massive", "--types", "stock_us_hist",
            "--start-date", "2026-09-28", "--symbols", "AAPL",
            "--root", root.as_posix(), "--print-tasks", env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "--end-date 2026-10-02" in r.stdout    # NYSE, not SSE's 09-30

    def test_batch_fails_when_a_unit_fails(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["STUB_EXIT"] = "1"; env["STUB_STATUS"] = "failed"
        r = run(
            self.BATCH,
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 1
        assert "SUMMARY total=1 done=0 empty=0 skip=0 fail=1 other=0" in r.stderr
        # The wrapper reports the failed unit once as WARNING; the batch must
        # not re-echo it or append a FAILED UNITS summary line.
        assert "[WARNING] fetch-wrapper: FAIL baostock/stock_daily@2026-11-27" in r.stderr, r.stderr
        assert "FAILED UNITS" not in r.stderr
        assert r.stderr.count("FAIL baostock/stock_daily@2026-11-27") == 1

    def test_batch_skips_processed_units(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        args = [
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27", "--root", root.as_posix(),
        ]
        assert run(self.BATCH, *args, env=env).returncode == 0
        r = run(self.BATCH, *args, env=env)  # second pass: done. skipped locally
        assert r.returncode == 0, r.stderr
        assert "SUMMARY total=0 done=0 empty=0 skip=0 fail=0 other=0 config_skip=0" in r.stderr
        assert "prefilter=1" in r.stderr
        assert "PREFILTER skipped=1 unit(s)" in r.stderr
        # only the first pass actually fetched
        assert len((root / ".stub_calls").read_text(encoding="utf-8").splitlines()) == 1

    def test_batch_expands_global_index_symbols(self, tmp_path, stub_bin, env):
        # Global indexes span 13 markets, so region_for_type cannot express
        # them; the group row carries --index (loop_global_index_code -> index)
        # and the runtime provider resolves the compiled-in 100.* secids.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH,
            "--source", "ftshare", "--types", "stock_index_global_hist",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--symbols", "auto", "--print-tasks", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        lines = r.stdout.splitlines()
        assert len(lines) == 1
        assert lines[0] == (
            "ftshare|hist|stock_index_global_hist"
            "|--start-date 2026-11-27 --end-date 2026-11-27|--symbol|SSE"
            "|loop_global_index_code"
        )

    def test_batch_resurrects_disabled_type_when_types_explicit(self, tmp_path, stub_bin, env):
        """An explicit --types opts a disabled type in; --source is only a filter."""
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--debug",
            "--types", "stock_hist_1m",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--symbols", "00700.HK", "--print-tasks", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "SKIP-TYPE stock_hist_1m: disabled" not in r.stderr
        assert any("tickflow|hist|stock_hist_1m|" in line for line in r.stdout.splitlines()), r.stdout

    def test_batch_skips_disabled_type_without_explicit_types(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH, "--debug",
            "--source", "tickflow", "--cat", "hist",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--symbols", "00700.HK", "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert "SKIP-TYPE stock_hist_1m: disabled" in r.stderr

    def test_batch_matches_across_sources(self, tmp_path, stub_bin, env):
        # No --source: every source enabling stock_daily runs, one serial
        # group per source (old-fetch semantics).
        root = tmp_path / "root"; root.mkdir()
        r = run(
            self.BATCH,
            "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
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
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=tushare total=1 done=1" in r.stderr
        assert "source=baostock" not in r.stderr

        r = run(
            self.BATCH,
            "--no-source", "tushare", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "SUMMARY source=baostock total=1 done=1" in r.stderr
        assert "source=tushare" not in r.stderr


class TestExpansion:
    """D24: expansion is pure -- no disk writes, no wrapper execution."""

    def test_print_tasks_golden(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-30",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        # §11.24 group-level row:
        # source|cat|type|date_args|item_args|exchange|loop;
        # dates ride one row (newest first), not one row per date.
        assert lines == [
            "baostock|daily|stock_daily|--date 2026-11-30,2026-11-27||SSE|",
        ]
        # Pure: nothing executed, no data/done tree created.
        assert not (root / "data").exists()
        assert not (root / ".stub_calls").exists()
        assert "BATCH sources=" not in r.stderr and "RUN " not in r.stderr

    def test_print_tasks_filters_and_loop(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "tushare", "--no-source", "baostock,tushare",
            "--types", "stock_daily", "--no-types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0 and r.stdout == ""

        # Loop type: one GROUP row, date range rides the row; the item slot
        # name (--index) marks the inner dimension but items are NOT expanded.
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "tushare", "--types", "stock_index_hist",
            "--start-date", "2026-11-01", "--end-date", "2026-11-30",
            "--symbols", "000001.SH,000300.SH",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        assert len(lines) == 1
        assert lines[0] == (
            "tushare|hist|stock_index_hist"
            "|--start-date 2026-11-01 --end-date 2026-11-30|--symbol|SSE|loop_index_code"
        )

    def test_print_tasks_explicit_date_list_rides_verbatim(self, tmp_path, stub_bin, env):
        # §11.24: --date D1,D2 is a legal comma list and must ride the group
        # row verbatim (newest first), never be handed to the calendar as a
        # single parseable date. hist + --date behaves the same way.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock", "--types", "stock_daily",
            "--date", "2026-11-30,2026-11-27",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "baostock|daily|stock_daily|--date 2026-11-30,2026-11-27||SSE|",
        ]
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "tushare", "--types", "stock_index_hist",
            "--date", "2026-11-27", "--symbols", "000001.SH",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "tushare|hist|stock_index_hist|--date 2026-11-27|--symbol|SSE|loop_index_code",
        ]

    def test_default_end_follows_each_rows_calendar(self, tmp_path, stub_bin, env):
        """The range end is each market's own previous session (B7).

        With the run day pinned to 2026-10-05 (CN National Day, US open) the
        Shanghai row must stop at 2026-09-30 while the New York row still
        reaches 2026-10-02 -- the old code applied one SSE-derived end to all.
        """
        root = tmp_path / "root"; root.mkdir()
        env["DFX_DATEX"] = "2026-10-05"
        r = run(
            SCRIPTS / "fetch_batch.sh",
            # stock_us_daily is disabled in batch/cron; --types opts it in.
            "--source", "baostock,massive",
            "--types", "stock_daily,stock_us_daily",
            "--start-date", "2026-09-28",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        rows = {line.split("|")[2]: line.split("|")[3] for line in r.stdout.splitlines()}
        assert rows["stock_daily"] == (
            "--date 2026-09-30,2026-09-29,2026-09-28"
        )
        assert rows["stock_us_daily"] == (
            "--date 2026-10-02,2026-10-01,2026-09-30,2026-09-29,2026-09-28"
        )

    def test_explicit_end_applies_to_every_calendar(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        env["DFX_DATEX"] = "2026-10-05"
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock,massive",  # mass. daily is disabled -> --types opts it in
            "--types", "stock_daily,stock_us_daily",
            "--start-date", "2026-09-28", "--end-date", "2026-09-30",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        rows = [line for line in r.stdout.splitlines()]
        assert any("|stock_daily|" in line for line in rows)
        assert any("|stock_us_daily|" in line for line in rows)
        for line in rows:
            date_args = line.split("|")[3]
            assert date_args.startswith("--date 2026-09-30"), line
            assert "2026-10" not in date_args

    def test_print_tasks_carries_configured_exchange(self, tmp_path, stub_bin, env):
        # The 6th column comes from adapter config (not the type name), so the
        # executor can expand hist ranges with the right calendar without any
        # prefix guessing. An explicit --calendar still wins.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "ohlcvault", "--types", "stock_hk_daily",
            "--date", "2026-11-27", "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "ohlcvault|daily|stock_hk_daily|--date 2026-11-27||HKEX|",
        ]

        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "ohlcvault", "--types", "stock_hk_daily",
            "--date", "2026-11-27", "--calendar", "SSE",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "ohlcvault|daily|stock_hk_daily|--date 2026-11-27||SSE|",
        ]


class TestExpansionHelpers:
    """The two pure helpers the executor leans on (batch.sh).

    Both are stubbed at the ``dfx::py`` / ``dfx::batch::load_symbols`` seam, so
    these assert *call shape* (how many interpreter spawns, which loop name) and
    not calendar correctness -- that belongs to darwin-calendar's own tests.
    """

    def _bash(self, script: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", script], env=env or os.environ.copy(),
            capture_output=True, text=True, timeout=120,
        )

    def test_trading_days_are_computed_once_per_calendar(self, tmp_path):
        """Expansion asks the calendar once per (start, end, calendar) triple.

        A 60-row adapter matrix has only a handful of distinct calendars;
        re-spawning python per row cost ~85s of the 95s expansion.
        """
        log = tmp_path / "calls.log"
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            f'dfx::py() {{ echo "$*" >> "{log.as_posix()}"; '
            'printf "2026-11-27\\n2026-11-30\\n"; }; '
            'dfx::batch::trading_days_into a 2026-11-01 2026-11-30 SSE; '
            'dfx::batch::trading_days_into b 2026-11-01 2026-11-30 SSE; '
            'dfx::batch::trading_days_into c 2026-11-01 2026-11-30 HKEX; '
            # Collapse the day lists so one line shows all three results.
            'printf "%s|%s|%s\\n" "${a//$\'\\n\'/,}" "${b//$\'\\n\'/,}" '
            '"${c//$\'\\n\'/,}"'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        # The cached calls still return the same days.
        assert r.stdout.strip() == (
            "2026-11-27,2026-11-30|2026-11-27,2026-11-30|2026-11-27,2026-11-30"
        )
        assert len(log.read_text(encoding="utf-8").splitlines()) == 2

    def test_days_prefetch_fills_every_calendar_in_one_call(self, tmp_path):
        """One interpreter serves all calendars; later lookups hit the cache."""
        log = tmp_path / "calls.log"
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            f'dfx::py() {{ echo "$*" >> "{log.as_posix()}"; '
            # cal <TAB> resolved end <TAB> comma-separated days
            'printf "SSE\\t2026-11-30\\t2026-11-27,2026-11-30\\n"; '
            'printf "HKEX\\t2026-11-30\\t2026-11-27\\n"; }; '
            'dfx::batch::days_prefetch 2026-11-01 2026-11-30 SSE HKEX; '
            'dfx::batch::trading_days_into a 2026-11-01 2026-11-30 SSE; '
            'dfx::batch::trading_days_into b 2026-11-01 2026-11-30 HKEX; '
            'printf "%s|%s\\n" "${a//$\'\\n\'/,}" "${b//$\'\\n\'/,}"'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "2026-11-27,2026-11-30|2026-11-27"
        assert len(log.read_text(encoding="utf-8").splitlines()) == 1

    def test_global_types_expand_weekends_only(self, tmp_path):
        """Global cross-section types rest only on Sat/Sun, not on the SSE calendar.

        stock_index_global_single used to inherit SSE, which claimed Christmas
        (2026-12-25, a NYSE/HKEX holiday) was a session and produced empty
        units for every western index while Tokyo traded.
        """
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            'dfx::batch::calendar_for_type_into cal stock_index_global_single 0 ""; '
            'echo "$cal"; '
            'dfx::batch::trading_days_into days 2026-12-24 2026-12-28 WEEKEND; '
            'printf "%s\\n" "${days//$\'\\n\'/ }"'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == "WEEKEND"
        # 12-24 Thu, 12-25 Fri (Christmas -- still a weekday), 12-26/27 weekend,
        # 12-28 Mon; NEWEST FIRST like the exchange calendars.
        assert lines[1].split() == ["2026-12-28", "2026-12-25", "2026-12-24"]

    def test_items_use_the_row_loop_without_reading_config(self, tmp_path):
        """The loop name rides the task row, so item expansion never re-reads config."""
        log = tmp_path / "calls.log"
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            f'dfx::py() {{ echo "PY $*" >> "{log.as_posix()}"; return 1; }}; '
            'dfx::batch::load_symbols() { echo "SYMS:$1:$2:$3"; }; '
            'dfx::batch::items stock_index_hist --index loop_index_code auto'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "SYMS:stock_index_hist:loop_index_code:auto"
        assert not log.exists(), "item expansion must not spawn python"

    def test_items_without_an_inner_dimension_do_nothing(self):
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            'dfx::py() { echo "PY $*"; return 1; }; '
            'dfx::batch::items stock_daily "" "" auto'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        assert r.stdout == ""

    def test_load_symbols_dispatches_the_configured_loop_ref(self):
        """The loop ref reaches the Python resolver verbatim; no suffix parsing."""
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            'dfx::py() { printf "PY:%s:%s:%s\\n" "$1" "$2" "$3"; }; '
            'dfx::batch::load_symbols stock_hist loop_symbols_from_stock_code_no_bj auto; '
            'dfx::batch::load_symbols stock_index_hist loop_index_code auto; '
            'dfx::batch::load_symbols stock_us_hist "" auto'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            "PY:-:cn:loop_symbols_from_stock_code_no_bj",
            "PY:-:cn:loop_index_code",
            "PY:-:us:",
        ]

    def test_load_symbols_explicit_list_bypasses_the_loop_handler(self):
        """A caller-supplied list is final: loop filtering only shapes auto."""
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            'dfx::py() { echo "PY $*"; return 1; }; '
            'dfx::batch::load_symbols stock_hist loop_symbols_from_stock_code_no_bj '
            '"600000.SH,830799.BJ"'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == ["600000.SH", "830799.BJ"]

    def test_expand_loop_less_hist_types_have_no_inner_dimension(self):
        """Types with ``loop: ""`` expand to one range unit, not a symbol loop."""
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            'dfx::batch::expand "" 0 '
            '"gold_hist,stock_market_hist,stock_sentiment_hist,stock_index_basic_hist" '
            '0 "" 0 2026-11-01 2026-11-30 "" 0 ""'
        )
        r = self._bash(script)
        assert r.returncode == 0, r.stderr
        rows = [line.split("|") for line in r.stdout.splitlines()]
        by_type = {row[2]: row for row in rows}
        for ftype in ("gold_hist", "stock_market_hist", "stock_sentiment_hist"):
            assert by_type[ftype][4] == "", (ftype, by_type[ftype])
            assert by_type[ftype][6] == ""
        assert by_type["stock_index_basic_hist"][4] == "--symbol"
        assert by_type["stock_index_basic_hist"][6] == "loop_index_code"


class TestParallelSourceIsolation:
    """Source groups run concurrently (--jobs), so per-handler scratch files
    must be unique even though $$ is the parent PID in every subshell."""

    def test_parallel_groups_do_not_share_items_temp_file(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"
        root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock,tushare", "--types", "stock_hist",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--symbols", "000001.SH",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "No such file or directory" not in r.stderr
        assert "unbound variable" not in r.stderr
        assert "SUMMARY source=baostock total=1 done=1" in r.stderr
        assert "SUMMARY source=tushare total=1 done=1" in r.stderr


class TestInterruptCleanup:
    """SIGINT/TERM stop_bg must terminate the whole descendant tree before the
    EXIT trap removes RESULTS_DIR, otherwise orphan wrappers/consumers flood
    stderr with "No such file or directory"."""

    def test_stop_bg_kills_descendant_tree_before_temp_cleanup(self, env):
        script = f'''
set -uo pipefail
. "{SCRIPTS / "lib" / "common.sh"}"
. "{SCRIPTS / "lib" / "batch.sh"}"
results="$(mktemp -d)"
trap 'rm -rf "$results"' EXIT
bash -c '
  d="$1"
  while :; do echo x >> "$d/out"; sleep 0.05; done
' _ "$results" &
root=$!
sleep 0.3
dfx::batch::stop_bg
if kill -0 "$root" 2>/dev/null; then echo "ROOT-ALIVE"; exit 1; fi
rm -rf "$results"
echo CLEAN
'''
        r = subprocess.run(
            ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60,
        )
        assert r.returncode == 0, r.stderr
        assert "CLEAN" in r.stdout
        assert "No such file or directory" not in r.stderr

    @pytest.mark.skipif(not Path("/proc/self").exists(), reason="token sweep requires Linux /proc")
    def test_stop_bg_kills_reparented_grandchildren(self, env):
        """SIGINT can kill run_group before stop_bg runs; grandchildren
        reparented to PID 1 are still discoverable via DFX_BATCH_TOKEN."""
        script = f'''
set -uo pipefail
. "{SCRIPTS / "lib" / "common.sh"}"
. "{SCRIPTS / "lib" / "batch.sh"}"
export DFX_BATCH_TOKEN="test-$$-$RANDOM"
results="$(mktemp -d)"
trap 'rm -rf "$results"' EXIT
bash -c '
  d="$1"
  bash -c "while :; do echo x >> \"\\$d/out\"; sleep 0.05; done" &
  wait
' _ "$results" &
root=$!
sleep 0.3
kill -KILL "$root" 2>/dev/null || true
wait "$root" 2>/dev/null || true
sleep 0.1
dfx::batch::stop_bg
rm -rf "$results"
echo CLEAN
'''
        r = subprocess.run(
            ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60,
        )
        assert r.returncode == 0, r.stderr
        assert "CLEAN" in r.stdout
        assert "No such file or directory" not in r.stderr


class TestExpandConfigValidation:
    """Types whose cli_args batch cannot supply are skipped at expansion with
    a SKIP-TYPE warning, instead of expanding into units that can only fail
    at the wrapper tier (exit 2). Pure expansion: no units, no disk writes."""

    def test_non_loop_type_needing_enum_is_skipped(self, tmp_path, stub_bin, env):
        # ftshare/stock_em_board_members_meta: cli_args=[date, board_code] with
        # no loop; batch expansion cannot supply --board-code, so it logs
        # SKIP-TYPE instead of expanding into failing wrapper calls.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh", "--debug",
            "--source", "ftshare", "--types", "stock_em_board_members_meta",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0
        assert r.stdout == ""
        assert "SKIP-TYPE ftshare/stock_em_board_members_meta: --board-code" in r.stderr
        assert not (root / "data").exists()

    def test_single_type_is_group_row(self, tmp_path, stub_bin, env):
        # baostock stock_index_single: loop × date (single category). §11.24
        # makes this legal -- the group row carries --date and the --index
        # item slot; the executor expands items at run time. No SKIP.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh", "--debug",
            "--source", "baostock", "--types", "stock_index_single",
            "--symbols", "000001.SH",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0
        # §11.24 single type: one group row carrying --date and the --index
        # item slot; items are NOT expanded (the executor does that at run
        # time). Compare line-wise: stdout lines end with '\n'.
        assert r.stdout.splitlines() == [
            "baostock|single|stock_index_single|--date 2026-11-27|--symbol|SSE"
            "|loop_index_code",
        ]
        assert "SKIP-TYPE" not in r.stderr
        assert not (root / "data").exists()

    def test_meta_defaults_to_today_single_date(self, tmp_path, stub_bin, env):
        """meta is a current snapshot: no --date means ONE run for today, not
        a full trading-calendar expansion from 1990-12-19."""
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh", "--cat", "meta",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        today = date.today().isoformat()
        rows = [line.split("|") for line in r.stdout.splitlines()]
        assert len(rows) == 2  # 2 enabled meta types (board/member metas disabled)
        assert all(row[1] == "meta" and row[3] == f"--date {today}" for row in rows)
        assert r.stderr.count("SKIP-TYPE ") == 0

    def test_meta_explicit_date_is_preserved(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh", "--cat", "meta", "--date", "2026-12-01",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 0, r.stderr
        rows = [line.split("|") for line in r.stdout.splitlines()]
        assert len(rows) == 2
        assert all(row[3] == "--date 2026-12-01" for row in rows)

    def test_meta_rejects_date_range(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh", "--cat", "meta",
            "--start-date", "2026-12-01", "--end-date", "2026-12-02",
            "--root", root.as_posix(), "--print-tasks",
            env=env,
        )
        assert r.returncode == 2
        assert r.stdout == ""
        assert "does not accept --start-date/--end-date/--month" in r.stderr

    def test_batch_summary_reports_config_skips(self, tmp_path, stub_bin, env):
        # Mixed run: stock_daily expands and runs; zzshare finance_pit needs a
        # static enum (--finance-table) the executor cannot supply -> skipped
        # at expansion and surfaced as config_skip in the SUMMARY.
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock,zzshare", "--types", "stock_daily,stock_finance_pit_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(),
            env=env,
        )
        assert r.returncode == 0, r.stderr + r.stdout
        assert "config_skips=1" in r.stderr
        assert "SUMMARY total=1 done=1 empty=0 skip=0 fail=0 other=0 config_skip=1" in r.stderr

    def test_unsatisfied_arg_pure(self, env):
        # Direct unit checks over the helper's decision table. §11.24: date/
        # start_date/end_date are supplied by the executor outer expansion,
        # symbol/index by the inner provider (only when the type has a loop);
        # a static enum (board_kind/finance_table/...) or an item arg on a
        # loop-less type is unsatisfiable.
        cases = [
            ("date", "0", ""),                                  # daily: satisfied
            ("date,symbol", "0", "symbol"),                     # loop-less but needs symbol
            ("symbol,start_date,end_date", "1", ""),            # hist: satisfied
            ("date,symbol", "1", ""),                           # single: satisfied (date + item)
            ("symbol", "1", ""),                                # loop, symbol only
            ("", "0", ""),                                      # nothing declared
            ("date,board_kind", "0", "board_kind"),             # static enum, unsatisfiable
            ("date,board_code", "0", "board_code"),             # loop-less item arg, unsatisfiable
        ]
        parts = []
        for i, (csv, looped, _) in enumerate(cases):
            parts.append(f'printf "%s=%s\\n" {i} "$(dfx::batch::unsatisfied_arg "{csv}" "{looped}")"')
        snippet = (
            "source "
            + (SCRIPTS / "lib" / "common.sh").as_posix()
            + "; source "
            + (SCRIPTS / "lib" / "batch.sh").as_posix()
            + "; " + "; ".join(parts)
        )
        r = subprocess.run(["bash", "-c", snippet], env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        got = dict(line.split("=", 1) for line in r.stdout.splitlines())
        assert got == {str(i): expected for i, (*_, expected) in enumerate(cases)}


class TestWorker:
    """D24: unified worker_run wraps darwin-shell with bounded concurrency."""

    def test_worker_run_stats_and_skip_codes(self, tmp_path, env):
        tasks = tmp_path / "tasks.txt"
        tasks.write_text("ok\nskip5\nskip6\nfail\n", encoding="utf-8", newline="\n")
        snippet = (
            'probe() { local id="$1" line="$2"; '
            '  case "$line" in ok) return 0;; skip5) return 5;; skip6) return 6;; *) return 1;; esac; }; '
            'declare -A ST=(); '
            'dfx::worker::run ' + tasks.as_posix() + ' probe 1 ST "5,6"; '
            'rc=$?; '
            'echo "STATS ${ST[total]:-0} ${ST[ok]:-0} ${ST[skip]:-0} ${ST[fail]:-0} RC $rc"; '
            'exit "$rc"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "worker.sh"))
        # fail counted -> non-zero, no fail-fast (all 4 tasks still ran)
        assert r.returncode != 0, r.stderr
        assert "STATS 4 1 2 1 RC" in r.stdout, r.stdout + r.stderr
        assert "safe-delete" not in r.stderr

    def test_worker_run_bounded_concurrency(self, tmp_path, env):
        tasks = tmp_path / "tasks.txt"
        tasks.write_text("a\nb\nc\nd\n", encoding="utf-8", newline="\n")
        # Concurrency probe: each handler records its start/end instant in a
        # dedicated file. Concurrent processes must NOT append to one shared
        # file -- POSIX O_APPEND is atomic but the Windows CRT append is not,
        # so a dropped line used to produce a spurious KeyError('end') on
        # ~20% of runs. One file per (tag, mode) removes that race entirely.
        # With max-parallel=2 at least one pair of tasks must overlap in time;
        # the 1.0s hold keeps the overlap window wide under scheduler jitter.
        probe = tmp_path / "timeline.py"
        probe.write_text(
            "import sys, time\n"
            "from pathlib import Path\n"
            "mode, tag, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]\n"
            "Path(out_dir, tag + '.' + mode).write_text(\n"
            "    f'{time.monotonic():.6f}\\n', encoding='utf-8'\n"
            ")\n",
            encoding="utf-8", newline="\n",
        )
        timeline_dir = tmp_path / "timeline"
        timeline_dir.mkdir()
        snippet = (
            'worker() { local id="$1" line="$2"; '
            '  ' + Path(sys.executable).as_posix() + ' ' + probe.as_posix() + ' start "$id" ' + timeline_dir.as_posix() + '; '
            '  sleep 1.0; '
            '  ' + Path(sys.executable).as_posix() + ' ' + probe.as_posix() + ' end "$id" ' + timeline_dir.as_posix() + '; '
            '  return 0; }; '
            'declare -A ST=(); '
            'dfx::worker::run ' + tasks.as_posix() + ' worker 2 ST; '
            'echo "STATS ${ST[total]:-0} ${ST[ok]:-0}"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "worker.sh"))
        assert r.returncode == 0, r.stderr
        assert "STATS 4 4" in r.stdout, r.stdout + r.stderr
        # Overlap = two tasks both live at the same instant; any real 2-wide
        # scheduler yields at least one such pair, whichever task happens to
        # finish first (a sorted starts/ends comparison is order-sensitive and
        # flaky under load).
        rows: dict[str, dict[str, float]] = {}
        for path in sorted(timeline_dir.glob("*.start")):
            rows.setdefault(path.stem, {})["start"] = float(
                path.read_text(encoding="utf-8").strip()
            )
        for path in sorted(timeline_dir.glob("*.end")):
            rows.setdefault(path.stem, {})["end"] = float(
                path.read_text(encoding="utf-8").strip()
            )
        assert len(rows) == 4, f"expected 4 tasks in timeline: {rows}"
        assert all(set(v) == {"start", "end"} for v in rows.values()), (
            f"incomplete timeline: {rows}"
        )
        tags = list(rows)
        assert any(
            rows[a]["start"] < rows[b]["end"] and rows[b]["start"] < rows[a]["end"]
            for i, a in enumerate(tags)
            for b in tags[i + 1:]
        ), f"no overlapping task pair: {rows}"

    def test_start_stage_forwards_on_exit_handler(self, tmp_path, env):
        """fetch needs --on-exit for SDK logout; the shared helper must pass it.

        Regression guard for the fetch_batch inline -> start_stage migration:
        dropping the sixth argument would leak SDK sessions until process exit.
        """
        captured = tmp_path / "worker_cmd.txt"
        snippet = (
            'dsh::worker::start() { printf "%s" "$5" > ' + captured.as_posix() + '; }; '
            'dfx::dsh::use() { return 0; }; '
            'dfx::worker::start_stage unit.1 ' + tmp_path.as_posix() + ' '
            'darwin_fetcher.worker:handle 500 1800 darwin_fetcher.worker:shutdown; '
            'echo "RC $?"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "worker.sh"))
        assert r.returncode == 0, r.stderr
        assert "RC 0" in r.stdout, r.stdout + r.stderr
        cmd = captured.read_text(encoding="utf-8")
        assert "--handler darwin_fetcher.worker:handle" in cmd, cmd
        assert "--on-exit darwin_fetcher.worker:shutdown" in cmd, cmd
        assert "--max-consecutive-failures 5" in cmd, cmd
        # Failure semantics owned by the server, not by handler prefixes.
        assert "--fail-codes 1,2,3,4,7,130" in cmd, cmd

    def test_start_stage_omits_breaker_when_stateless(self, tmp_path, env):
        """Stateless stage workers (clean/select/derive, empty on_exit) must not
        enable --max-consecutive-failures, so a run of bad files never kills the
        resident worker for the rest of the batch."""
        captured = tmp_path / "worker_cmd.txt"
        snippet = (
            'dsh::worker::start() { printf "%s" "$5" > ' + captured.as_posix() + '; }; '
            'dfx::dsh::use() { return 0; }; '
            'dfx::worker::start_stage clean.1 ' + tmp_path.as_posix() + ' '
            'darwin_fetcher.worker_stages:handle 500 1800 "" 1,2,3,4,7,130; '
            'echo "RC $?"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "worker.sh"))
        assert r.returncode == 0, r.stderr
        assert "RC 0" in r.stdout, r.stdout + r.stderr
        cmd = captured.read_text(encoding="utf-8")
        assert "--handler darwin_fetcher.worker_stages:handle" in cmd, cmd
        assert "--max-consecutive-failures" not in cmd, cmd

    def test_done_write_and_clear_preserve_suffix_siblings(self, tmp_path, env):
        """Short tickers (e.g. `C`) must not delete sibling records (`done.AAC.json`)
        whose filenames end with the same suffix."""
        base = tmp_path / "done"
        base.mkdir()
        snippet = (
            f'dfx::done::write "{base.as_posix()}" AAC "done." fetch tickflow stock_us_hist '
            f'm.json "" 0 2026-12-22T00:00:00Z 2026-12-22T00:00:01Z >/dev/null; '
            f'dfx::done::write "{base.as_posix()}" C "done." fetch tickflow stock_us_hist '
            f'm.json "" 0 2026-12-22T00:00:02Z 2026-12-22T00:00:03Z >/dev/null; '
            f'test -f "{base.as_posix()}/done.AAC.json" && echo "AFTER_WRITE=OK"; '
            f'dfx::done::clear "{base.as_posix()}" C; '
            f'test -f "{base.as_posix()}/done.AAC.json" && echo "AFTER_CLEAR=OK"; '
            f'test ! -f "{base.as_posix()}/done.C.json" && echo "C_CLEARED=OK"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "done.sh"))
        assert r.returncode == 0, r.stderr + r.stdout
        assert "AFTER_WRITE=OK" in r.stdout, r.stdout
        assert "AFTER_CLEAR=OK" in r.stdout, r.stdout
        assert "C_CLEARED=OK" in r.stdout, r.stdout

    def test_wrapper_payload_carries_suspicious_empty_marker(self, tmp_path, env):
        """A resident worker cannot inherit wrapper env; the marker goes in field 13."""
        marker = tmp_path / ".susp.ABC12"
        snippet = (
            'snippet="$(sed -n \'/^# One payload shape/,/^resolved=""/p\' '
            f'"{SCRIPTS / "fetch_wrapper.sh"}" | sed \'$d\')"; '
            'eval "$snippet"; '
            'export ROOT=/tmp/root SOURCE=baostock FTYPE=stock_daily '
            'DATE=2026-11-27 SYMBOL="" BOARD="" START="" END="" '
            'OVERWRITE=0 CSV=0 DRY_RUN=0; '
            f'expected="$(dfx::worker::native_path "{marker.as_posix()}")"; '
            f'DFX_SUSPICIOUS_EMPTY_MARKER="{marker.as_posix()}" worker_payload fetch; echo; '
            'worker_payload resolve; echo; printf "EXPECTED=%s\\n" "$expected"'
        )
        r = run_bash_inline(snippet, env, libs=("common.sh", "worker.sh"))
        assert r.returncode == 0, r.stderr + r.stdout
        fetch_line, resolve_line, expected_line = r.stdout.splitlines()
        assert fetch_line.split("|")[12] == expected_line.split("=", 1)[1]
        assert resolve_line.split("|")[12] == ""


class TestRotateLogs:
    SCRIPT = SCRIPTS / "utils" / "rotate_logs.sh"
    DATE = "2026-12-21"

    def _logs(self, tmp_path: Path) -> Path:
        d = tmp_path / "logs"
        d.mkdir(exist_ok=True)
        return d

    def test_rotates_into_date_dir_and_recreates_empty(self, tmp_path, env):
        logs = self._logs(tmp_path)
        (logs / "fetch-wrapper.log").write_text("yesterday line\n", encoding="utf-8")
        (logs / "clean.log").write_text("old content\n", encoding="utf-8")
        (logs / "empty.log").write_text("", encoding="utf-8")
        (logs / "keep.txt").write_text("not a log\n", encoding="utf-8")

        r = run(self.SCRIPT, "--date", self.DATE, "--log-dir", logs.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr

        dest = logs / "old" / self.DATE
        assert (dest / "fetch-wrapper.log").read_text(encoding="utf-8") == "yesterday line\n"
        assert (dest / "clean.log").read_text(encoding="utf-8") == "old content\n"
        # Non-empty logs are recreated empty at their original paths.
        assert (logs / "fetch-wrapper.log").read_text(encoding="utf-8") == ""
        assert (logs / "clean.log").read_text(encoding="utf-8") == ""
        # Zero-byte logs and non-.log files are untouched and not archived.
        assert not (dest / "empty.log").exists()
        assert (logs / "keep.txt").read_text(encoding="utf-8") == "not a log\n"

    def test_skips_when_date_dir_exists(self, tmp_path, env):
        logs = self._logs(tmp_path)
        (logs / "fetch.log").write_text("today\n", encoding="utf-8")
        dest = logs / "old" / self.DATE
        dest.mkdir(parents=True)
        (dest / "manual.txt").write_text("manual rotate\n", encoding="utf-8")

        r = run(self.SCRIPT, "--debug", "--date", self.DATE, "--log-dir", logs.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert (logs / "fetch.log").read_text(encoding="utf-8") == "today\n"
        assert (dest / "manual.txt").read_text(encoding="utf-8") == "manual rotate\n"
        assert not (dest / "fetch.log").exists()
        assert "skip" in r.stderr.lower()

    def test_dry_run_writes_nothing(self, tmp_path, env):
        logs = self._logs(tmp_path)
        (logs / "fetch.log").write_text("line\n", encoding="utf-8")

        r = run(self.SCRIPT, "--date", self.DATE, "--log-dir", logs.as_posix(),
                "--root", tmp_path.as_posix(), "--dry-run", env=env)
        assert r.returncode == 0, r.stderr
        assert (logs / "fetch.log").read_text(encoding="utf-8") == "line\n"
        assert not (logs / "old").exists()
        assert "dry-run" in r.stderr.lower()

    def test_creates_marker_for_empty_day(self, tmp_path, env):
        logs = self._logs(tmp_path)
        r = run(self.SCRIPT, "--date", self.DATE, "--log-dir", logs.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert (logs / "old" / self.DATE).is_dir()

    def test_rejects_invalid_date(self, tmp_path, env):
        logs = self._logs(tmp_path)
        r = run(self.SCRIPT, "--date", "not-a-date", "--log-dir", logs.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 2
        assert "invalid --date" in r.stderr


class TestRepairFetch:
    SCRIPT = SCRIPTS / "utils" / "repair_fetch.sh"

    def _tree(self, tmp_path: Path) -> Path:
        (tmp_path / "data/raw/tickflow/stock_us_hist/20261001_20261031").mkdir(parents=True)
        return tmp_path

    def _orphan_raw(self, root: Path, symbol: str, rows: int = 100) -> str:
        rel = f"data/raw/tickflow/stock_us_hist/20261001_20261031/{symbol}.parquet"
        (root / rel).write_bytes(b"parquet")
        (root / (rel + ".meta.json")).write_text(
            json.dumps({"status": "success", "rows": rows, "params": {"attempts": 1}}),
            encoding="utf-8",
        )
        return rel

    def _fail_record(self, root: Path, day: str) -> Path:
        d = root / "data/done/fetch/tushare/gold_daily/2025"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"fail.{day}.json"
        p.write_text(json.dumps({
            "stage": "fetch", "unit": day, "source": "tushare", "type": "gold_daily",
            "exit_code": 1, "status": "error", "error": "network timeout", "rows": 0,
            "manifest_path": f"data/raw/tushare/gold_daily/2025/{day}.parquet.meta.json",
            "data_path": f"data/raw/tushare/gold_daily/2025/{day}.parquet",
            "cmd": ["fetch_wrapper.sh", "--source", "tushare", "--type", "gold_daily",
                    "--date", day],
        }), encoding="utf-8")
        return p

    def test_report_only_writes_nothing(self, tmp_path, env):
        root = self._tree(tmp_path)
        self._orphan_raw(root, "AAC")
        r = run(self.SCRIPT, "--root", root.as_posix(), "--no-worker", env=env)
        assert r.returncode == 0, r.stderr
        assert "backfill=1" in r.stderr
        assert "missing_symbols=0" in r.stderr
        assert "report-only" in r.stderr
        assert not list((root / "data/done").rglob("*.json"))

    def test_apply_backfills_done_and_emits_event(self, tmp_path, env):
        root = self._tree(tmp_path)
        self._orphan_raw(root, "AAC")
        self._orphan_raw(root, "C")  # short sibling: must not be collapsed
        e = dict(env)
        e["DFX_EVENT_QUEUE_DIR"] = (root / "run/events/fetch").as_posix()
        r = run(self.SCRIPT, "--root", root.as_posix(), "--apply", "--no-worker", env=e)
        assert r.returncode == 0, r.stderr
        base = root / "data/done/fetch/tickflow/stock_us_hist/20261001_20261031"
        assert (base / "done.AAC.json").is_file()
        assert (base / "done.C.json").is_file()
        rec = json.loads((base / "done.AAC.json").read_text(encoding="utf-8"))
        assert rec["rebuilt"] is True and rec["cmd"] == []
        assert rec["rows"] == 100 and rec["source"] == "tickflow"
        assert list((root / "run/events/fetch/pending").glob("*.json")) or \
               list((root / "run/events/fetch").rglob("*.json"))

    def test_apply_replays_fail_via_wrapper(self, tmp_path, env):
        root = self._tree(tmp_path)
        fail = self._fail_record(root, "2025-09-30")
        stub_dir = tmp_path / "stub"
        stub_dir.mkdir()
        stub = stub_dir / "fetch_wrapper.sh"
        log = tmp_path / "calls.log"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\n' \"$*\" >> \"{log.as_posix()}\"\n"
            "exit 0\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        e = dict(env)
        e["DFX_WRAPPER_OVERRIDE"] = stub.as_posix()
        r = run(self.SCRIPT, "--root", root.as_posix(), "--apply", "--no-worker", env=e)
        assert r.returncode == 0, r.stderr
        assert "retry_fail=1" in r.stderr
        calls = log.read_text(encoding="utf-8")
        assert "--run" in calls and fail.name in calls and "--root" in calls

    def test_apply_fetches_missing_symbols_via_wrapper(self, tmp_path, env):
        root = self._tree(tmp_path)
        stub_dir = tmp_path / "stub"
        stub_dir.mkdir()
        checker = stub_dir / "check_fetch.py"
        checker.write_text(
            "import json\n"
            "print(json.dumps({'summary': [], 'repair': {'backfill': [], 'retry_fail': [], "
            "'missing_symbols': [{'source': 'baostock', 'type': 'stock_hist', "
            "'date_key': '20261101_20261130', 'symbol': '000002.SZ', "
            "'date_args': '--start-date 20261101 --end-date 20261130'}]}}))\n",
            encoding="utf-8",
        )
        log = tmp_path / "calls.log"
        wrapper = stub_dir / "fetch_wrapper.sh"
        wrapper.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\n' \"$*\" >> \"{log.as_posix()}\"\n"
            "exit 0\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        e = dict(env)
        e["DFX_CHECKER_OVERRIDE"] = checker.as_posix()
        e["DFX_WRAPPER_OVERRIDE"] = wrapper.as_posix()
        r = run(self.SCRIPT, "--root", root.as_posix(), "--apply", "--no-worker", env=e)
        assert r.returncode == 0, r.stderr
        assert "missing_symbols=1" in r.stderr
        assert "MISSING ok=1 fail=0" in r.stderr
        calls = log.read_text(encoding="utf-8")
        assert ("--source baostock --type stock_hist --start-date 20261101 "
                "--end-date 20261130 --symbol 000002.SZ --root") in calls

    def test_checker_failure_is_reported(self, tmp_path, env):
        root = self._tree(tmp_path)
        stub_dir = tmp_path / "stub"
        stub_dir.mkdir()
        bad = stub_dir / "check_fetch.py"
        bad.write_text("import sys; sys.exit(9)\n", encoding="utf-8")
        e = dict(env)
        e["DFX_CHECKER_OVERRIDE"] = bad.as_posix()
        r = run(self.SCRIPT, "--root", root.as_posix(), env=e)
        assert r.returncode == 2
        assert "checker failed" in r.stderr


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


class TestBatchNotify:
    """--notify on batch scripts: opt-in, best-effort, exit code unchanged."""

    BATCH = SCRIPTS / "fetch_batch.sh"

    def _stub_curl(self, tmp_path: Path) -> Path:
        stub = tmp_path / "stub_curl.sh"
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'echo CALLED >> "' + (tmp_path / "curl_calls").as_posix() + '"\n'
            'printf \'{"errcode":0}\\n200\\n\'\n',
            encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        return stub

    def test_notify_off_by_default(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._stub_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-11-27", "--root", root.as_posix(), env=e)
        assert r.returncode == 0, r.stderr
        assert not (tmp_path / "curl_calls").exists()

    def test_notify_posts_and_keeps_exit_code(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._stub_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-11-27", "--notify", "--root", root.as_posix(), env=e)
        assert r.returncode == 0, r.stderr
        assert (tmp_path / "curl_calls").read_text(encoding="utf-8").strip() == "CALLED"
        assert "SUMMARY total=" in r.stderr

    def test_notify_failure_does_not_fail_batch(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        stub = tmp_path / "fail_curl.sh"
        stub.write_text('#!/usr/bin/env bash\nexit 7\n', encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = stub.as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-11-27", "--notify", "--root", root.as_posix(), env=e)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY total=" in r.stderr
        assert "notify: WeCom curl failed" in r.stderr

    def _payload_curl(self, tmp_path: Path) -> Path:
        stub = tmp_path / "payload_curl.sh"
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'while [ $# -gt 0 ]; do\n'
            '  if [ "$1" = "-d" ]; then shift; printf "%s\\n" "$1" > "' +
            (tmp_path / "payload.json").as_posix() + '"; fi\n'
            '  shift\n'
            'done\n'
            'printf \'{"errcode":0}\\n200\\n\'\n',
            encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        return stub

    def test_notify_success_reports_event_status_and_duration(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._payload_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-11-27", "--notify", "--root", root.as_posix(), env=e)
        assert r.returncode == 0, r.stderr
        content = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))["text"]["content"]
        assert "[OK]" in content
        assert "Status: success" in content
        assert "Duration: " in content and "s" in content
        assert "Exit code: 0" in content
        assert "fetch_batch.sh --source baostock --types stock_daily" in content
        assert "dsh::notify:" not in content
        assert "notify: WeCom message sent" in r.stderr

    def test_notify_failure_reports_error_event_and_keeps_exit_code(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._payload_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        e["STUB_EXIT"] = "2"
        r = run(self.BATCH, "--source", "baostock", "--types", "stock_daily",
                "--date", "2026-11-27", "--notify", "--root", root.as_posix(), env=e)
        assert r.returncode == 1, r.stderr
        content = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))["text"]["content"]
        assert "[FAIL]" in content
        assert "Status: failed" in content
        assert "Exit code: 1" in content
        assert "Duration: " in content


class TestNotifyLib:
    """WeCom transport: payload, opt-out, best-effort failures."""

    def _run(self, snippet: str, env: dict):
        return run_bash_inline(snippet, env, libs=("common.sh", "stats.sh", "notify.sh"))

    def test_transport_posts_payload_via_stub_curl(self, tmp_path, env):
        stub = tmp_path / "stub_curl.sh"
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'while [ $# -gt 0 ]; do\n'
            '  if [ "$1" = "-d" ]; then shift; printf "%s\\n" "$1" > "' +
            (tmp_path / "payload.json").as_posix() + '"; fi\n'
            '  shift\n'
            'done\n'
            'printf \'{"errcode":0}\\n200\\n\'\n',
            encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = stub.as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = self._run(
            'dfx::notify::setup || exit 3; '
            'dfx::notify::wecom_transport done wecom <<< "hello from fetch"', e,
        )
        assert r.returncode == 0, r.stderr
        payload = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))
        assert payload["msgtype"] == "text"
        assert payload["text"]["content"] == "hello from fetch"

    def test_no_key_skips_without_error(self, tmp_path, env):
        e = dict(env)
        # Isolate .env so the project's WX_ROBOT_KEY cannot be re-loaded.
        e["DFX_PROJECT_DIR"] = tmp_path.as_posix()
        e.pop("WX_ROBOT_KEY", None)
        stub = tmp_path / "stub_curl.sh"
        stub.write_text('#!/usr/bin/env bash\necho CALLED\n', encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        e["DARWIN_NOTIFY_CURL"] = stub.as_posix()
        r = self._run(
            'dfx::notify::setup || exit 3; '
            'dfx::notify::wecom_transport done wecom <<< "msg"', e,
        )
        assert r.returncode == 0, r.stderr
        assert "WX_ROBOT_KEY not set" in r.stderr
        assert "CALLED" not in r.stdout  # curl never invoked

    def test_curl_failure_does_not_raise(self, tmp_path, env):
        stub = tmp_path / "stub_curl.sh"
        stub.write_text('#!/usr/bin/env bash\nexit 7\n', encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = stub.as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = self._run(
            'dfx::notify::setup || exit 3; '
            'dfx::notify::wecom_transport done wecom <<< "msg"; echo AFTER',
            e,
        )
        assert r.returncode == 0, r.stderr
        assert "AFTER" in r.stdout
        assert "curl failed" in r.stderr

    def _payload_curl(self, tmp_path: Path) -> Path:
        stub = tmp_path / "payload_curl.sh"
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'while [ $# -gt 0 ]; do\n'
            '  if [ "$1" = "-d" ]; then shift; printf "%s\\n" "$1" > "' +
            (tmp_path / "payload.json").as_posix() + '"; fi\n'
            '  shift\n'
            'done\n'
            'printf \'{"errcode":0}\\n200\\n\'\n',
            encoding="utf-8", newline="\n")
        stub.chmod(0o755)
        return stub

    def test_derive_status_from_event_and_counters(self, env):
        snippet = (
            'declare -gA R=([counter.total]=5 [counter.done]=3 [counter.empty]=0 '
            '[counter.skip]=0 [counter.fail]=2 [counter.other]=0); '
            'dfx::notify::derive_status done R; '
            'dfx::notify::derive_status error R; '
            'dfx::notify::derive_status interrupt R; '
            'declare -gA R2=([counter.total]=0 [counter.done]=0 [counter.skip]=0 '
            '[counter.fail]=0 [counter.other]=0); '
            'dfx::notify::derive_status done R2; '
            'declare -gA R3=([counter.total]=2 [counter.done]=0 [counter.skip]=2 '
            '[counter.fail]=0 [counter.other]=0); '
            'dfx::notify::derive_status done R3'
        )
        r = self._run(snippet, env)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == ["partial", "partial", "interrupted", "empty", "skipped"]

    def test_send_result_renders_event_status_duration_and_script(self, tmp_path, env):
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._payload_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = self._run(
            'dfx::stats::record_only 4 3 0 0 1 0; '
            'STARTED_AT=$(( $(date +%s) - 42 )); '
            'DFX_NOTIFY_SCRIPT="fetch_batch.sh"; '
            'DFX_NOTIFY_ARGS="--cat daily,single --date 2026-12-25"; '
            'dfx::notify::send_result "" 1 "$STARTED_AT"', e,
        )
        assert r.returncode == 0, r.stderr
        content = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))["text"]["content"]
        assert "[FAIL]" in content
        assert "Status: partial" in content
        assert re.search(r"Duration: 4[23]s", content), content
        assert "Exit code: 1" in content
        assert "fetch_batch.sh --cat daily,single --date 2026-12-25" in content
        assert "dsh::notify:" not in content
        assert "notify: WeCom message sent" in r.stderr

    def test_send_result_interrupt_without_prior_result(self, tmp_path, env):
        e = dict(env)
        e["DARWIN_NOTIFY_CURL"] = self._payload_curl(tmp_path).as_posix()
        e["WX_ROBOT_KEY"] = "test-key"
        r = self._run(
            'STARTED_AT=$(( $(date +%s) - 5 )); '
            'dfx::notify::send_result "" 130 "$STARTED_AT"', e,
        )
        assert r.returncode == 0, r.stderr
        content = json.loads((tmp_path / "payload.json").read_text(encoding="utf-8"))["text"]["content"]
        assert "[STOP]" in content
        assert "Status: interrupted" in content
        assert re.search(r"Duration: [56]s", content), content
        assert "Exit code: 130" in content


class TestStatsLib:
    """Stage summary keeps the legacy text and also feeds dsh::stats."""

    def _run(self, snippet: str, env: dict):
        return run_bash_inline(snippet, env, libs=("common.sh", "stats.sh"))

    def test_summary_format_unchanged(self, env):
        r = self._run('dfx::stats::summary "" 10 4 2 3 1 0', env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY total=10 done=4 empty=2 skip=3 fail=1 other=0" in r.stderr
        assert r.stdout == ""

    def test_summary_with_label_and_config_skip(self, env):
        r = self._run('dfx::stats::summary "(select)" 10 4 2 3 1 0 2', env)
        assert r.returncode == 0, r.stderr
        assert "SUMMARY (select) total=10 done=4 empty=2 skip=3 fail=1 other=0 config_skip=2" in r.stderr

    def test_summary_records_into_dsh_stats(self, env):
        r = self._run(
            'dfx::stats::summary "" 10 4 2 3 1 0 >/dev/null 2>&1; '
            'declare -A R=(); dsh::stats::result --into R; '
            'echo "done=${R[counter.done]} fail=${R[counter.fail]} total=${R[counter.total]}"',
            env,
        )
        assert r.returncode == 0, r.stderr
        assert "done=4 fail=1 total=10" in r.stdout


class TestHelp:
    """--help is a terminal outcome: exit 0, header block only."""

    def test_help_exits_zero_and_prints_only_the_header(self):
        r = subprocess.run(
            ["bash", str(SCRIPTS / "fetch_batch.sh"), "--help"],
            capture_output=True, text=True, timeout=120,
        )
        assert r.returncode == 0, r.stderr
        assert "fetch_batch.sh - the orchestration tier" in r.stderr
        assert "--no-prefilter" in r.stderr
        # Implementation notes below the header must not leak into the help.
        assert "set -uo pipefail" not in r.stderr
        assert "PREFILTER_OFF" not in r.stderr
        # Printed once, not twice (the old path fell through to usage again).
        assert r.stderr.count("Usage:") == 1

    def test_wrapper_help_exits_zero(self):
        r = subprocess.run(
            ["bash", str(SCRIPTS / "fetch_wrapper.sh"), "--help"],
            capture_output=True, text=True, timeout=120,
        )
        assert r.returncode == 0, r.stderr
        assert "fetch_wrapper.sh --source SRC" in r.stderr


class TestCliHelper:
    """Shared dfx::cli helper: aliases, help, unknown args, flag folding."""

    def _run(self, snippet: str, env: dict):
        return run_bash_inline(snippet, env, libs=("common.sh",))

    def test_underscore_aliases_are_rejected(self, env):
        """No old-fetch underscore aliases: they fail as unknown arguments."""
        r = self._run(
            'usage() { echo HELP; }; '
            'dfx::cli::begin t; dfx::cli::value t start-date --into START; '
            'dfx::cli::finish t usage -- --last_month --start_date 2026-01-01', env,
        )
        assert r.returncode != 0
        assert "unknown argument" in r.stderr.lower()

    def test_finish_help_returns_zero(self, env):
        r = self._run(
            'usage() { echo HELP; }; '
            'dfx::cli::begin t; dfx::cli::value t root --into ROOT; '
            'dfx::cli::finish t usage -- --help', env,
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "HELP"

    def test_finish_rejects_unknown(self, env):
        r = self._run(
            'usage() { echo HELP; }; '
            'dfx::cli::begin t; dfx::cli::value t root --into ROOT; '
            'dfx::cli::finish t usage -- --bogus x', env,
        )
        assert r.returncode != 0
        assert "unknown argument" in r.stderr.lower()

    def test_finish_folds_flags(self, env):
        r = self._run(
            'usage() { echo HELP; }; CSV=0; PRINT_TASKS=0; '
            'dfx::cli::begin t; '
            'dfx::cli::flag t csv --into CSV_FLAG; '
            'dfx::cli::flag t print-tasks --into PRINT_TASKS_FLAG; '
            'dfx::cli::finish t usage CSV_FLAG PRINT_TASKS_FLAG -- --csv --print-tasks; '
            'echo "csv=$CSV print=$PRINT_TASKS"', env,
        )
        assert r.returncode == 0, r.stderr
        assert "csv=1 print=1" in r.stdout


class TestSliceHistCli:
    """slice_hist.sh rides the shared dfx::cli helper: kebab-only options,
    help interception, unknown-argument rejection (no old-fetch aliases)."""

    SCRIPT = SCRIPTS / "utils" / "slice_hist.sh"

    def _env(self, tmp_path: Path, env: dict) -> dict:
        e = dict(env)
        # Keep the task/skip scratch off the machine-wide /tmp.
        e["SLICE_SCRATCH_DIR"] = (tmp_path / "scratch").as_posix()
        return e

    def _root(self, tmp_path: Path) -> Path:
        root = tmp_path / "root"
        (root / "data" / "clean").mkdir(parents=True)
        return root

    def test_help_exits_zero_without_summary(self, tmp_path, env):
        r = run(self.SCRIPT, "--help", env=self._env(tmp_path, env))
        assert r.returncode == 0, r.stderr
        assert "--no-clean-type" in r.stderr
        assert "summary" not in r.stderr.lower()

    def test_underscore_alias_is_rejected(self, tmp_path, env):
        root = self._root(tmp_path)
        r = run(
            self.SCRIPT, "--no_source", "ftshare", "--root", root.as_posix(),
            env=self._env(tmp_path, env),
        )
        assert r.returncode != 0
        assert "unknown argument" in r.stderr.lower()

    def test_dry_run_on_empty_root(self, tmp_path, env):
        root = self._root(tmp_path)
        # --scan/--cache pin the trees explicitly: the config-exported
        # DFX_CLEAN_BASE_DIR points at the repo root, not this temp root.
        r = run(
            self.SCRIPT, "--dry-run",
            "--scan", (root / "data" / "clean").as_posix(),
            "--cache", (root / "data" / "cache").as_posix(),
            "--root", root.as_posix(), env=self._env(tmp_path, env),
        )
        assert r.returncode == 0, r.stderr
        assert "nothing to slice" in r.stderr

    def test_flag_flag_sequence_parses(self, tmp_path, env):
        """A flag followed by another flag must not trip value validation."""
        root = self._root(tmp_path)
        r = run(
            self.SCRIPT, "--no-require-complete", "--force", "--dry-run",
            "--scan", (root / "data" / "clean").as_posix(),
            "--cache", (root / "data" / "cache").as_posix(),
            "--root", root.as_posix(), env=self._env(tmp_path, env),
        )
        assert r.returncode == 0, r.stderr
        assert "requires a value" not in r.stderr.lower()


class TestLogging:
    """Business logging: leveled, persisted, and never on stdout.

    darwin-fetcher is application code, so the shell tier keeps a leveled log
    delegated to darwin-shell's dsh::log, with a filesystem-free fallback when
    darwin-shell is unavailable. The machine-readable stdout contract (e.g.
    WRAPPER_RESULT) must stay untouched.
    """

    def _run_lib(self, tmp_path: Path, snippet: str, extra_env: dict | None = None):
        e = os.environ.copy()
        e["DFX_PROJECT_DIR"] = tmp_path.as_posix()
        # Point at the sibling checkout so dsh::log is loadable (production parity).
        e["DARWIN_SH_LIB_DIR"] = (REPO.parent / "darwin-shell" / "src"
                                  / "darwin_shell" / "share").as_posix()
        if extra_env:
            e.update(extra_env)
        full = f'. "{SCRIPTS / "lib" / "common.sh"}"; {snippet}'
        return subprocess.run(["bash", "-c", full], env=e, capture_output=True,
                              text=True, timeout=60)

    def test_leveled_output_has_level_tag_and_component(self, tmp_path):
        r = self._run_lib(
            tmp_path,
            'dfx::log::init --root "$PWD" --name mycomp --stderr-only || exit 3; '
            'dfx::log::info "hello info"; '
            'dfx::log::warn "hello warn"; '
            'dfx::log::error "hello boom"',
        )
        assert r.returncode == 0, r.stderr
        assert "[INFO] mycomp: hello info" in r.stderr
        assert "[WARNING] mycomp: hello warn" in r.stderr
        assert "[ERROR] mycomp: hello boom" in r.stderr
        assert r.stdout == ""  # logging never touches stdout

    def test_init_persists_lines_to_the_log_file(self, tmp_path):
        r = self._run_lib(
            tmp_path,
            'dfx::log::init --root "$DFX_TEST_ROOT" --name persist || exit 3; '
            'dfx::log::info "first"; dfx::log::error "second"',
            {"DFX_TEST_ROOT": tmp_path.as_posix()},
        )
        assert r.returncode == 0, r.stderr
        log = tmp_path / "run" / "logs" / "persist.log"
        assert log.is_file()
        body = log.read_text(encoding="utf-8")
        assert "first" in body and "second" in body

    def test_fallback_when_darwin_shell_unavailable(self, tmp_path):
        # Mask module discovery so the printf fallback is exercised. Output
        # must still carry a level tag and must not fail the caller.
        r = self._run_lib(
            tmp_path,
            'dfx::log::load_dsh() { return 1; }; '
            'dfx::log::info "offline info"; '
            'dfx::log::error "offline err"',
            {"DFX_TEST_ROOT": tmp_path.as_posix()},
        )
        assert r.returncode == 0, r.stderr
        assert "[INFO] offline info" in r.stderr
        assert "[ERROR] offline err" in r.stderr
        assert not (tmp_path / "run" / "logs").exists()

    def test_wrapper_persists_unit_log(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_wrapper.sh", "--debug",
            "--source", "baostock", "--type", "stock_daily", "--date", "2026-11-27",
            "--root", root.as_posix(), env=env,
        )
        assert r.returncode == 0, r.stderr
        log = tmp_path / "run" / "logs" / "fetch-wrapper.log"
        assert log.is_file()
        assert "RUN baostock/stock_daily@2026-11-27" in log.read_text(encoding="utf-8")

    def test_print_tasks_stays_filesystem_free(self, tmp_path, stub_bin, env):
        root = tmp_path / "root"; root.mkdir()
        r = run(
            SCRIPTS / "fetch_batch.sh",
            "--source", "baostock", "--types", "stock_daily",
            "--start-date", "2026-11-27", "--end-date", "2026-11-27",
            "--root", root.as_posix(), "--print-tasks", env=env,
        )
        assert r.returncode == 0, r.stderr
        assert not (tmp_path / "run" / "logs").exists()


class TestPrefilter:
    """Unified date × item pre-filter against the real python tier.

    The shell resolves the whole unit plane in ONE `--resolve-paths
    --units-stdin` process (date_key/filename are python-owned, HANDOFF §18)
    and checks ONLY done./skip. locally; empty./fail. go to the wrapper where
    the shared cross-day 3-attempt budget is enforced.
    """

    def _real_env(self) -> dict:
        env = os.environ.copy()
        exe = Path(sys.executable).parent / (
            "darwin-fetch.exe" if os.name == "nt" else "darwin-fetch"
        )
        env["DARWIN_FETCHER_BIN"] = exe.as_posix()
        env["DARWIN_FETCHER_PYTHON"] = Path(sys.executable).as_posix()
        return env

    def _run_units(
        self, tmp_path, units, overwrite=0, prefilter=1, env=None,
        ftype="stock_hist", date_spec="--start-date 2026-12-04 --end-date 2026-12-04",
    ):
        root = tmp_path / "root"
        root.mkdir(exist_ok=True)
        units_file = tmp_path / "units.tsv"
        units_file.write_text(units, encoding="utf-8", newline="\n")
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "done.sh"}"; '
            f'. "{SCRIPTS / "lib" / "batch.sh"}"; '
            f'cat "{units_file.as_posix()}" | dfx::batch::pending_units '
            f'"{root.as_posix()}" {overwrite} {prefilter} baostock {ftype} "{date_spec}"'
        )
        r = subprocess.run(
            ["bash", "-c", script], env=env or self._real_env(),
            capture_output=True, text=True, timeout=180,
        )
        assert r.returncode == 0, r.stderr
        return root, [line for line in r.stdout.splitlines() if line]

    def _done_dir(self, root: Path) -> Path:
        # A per-day hist unit keys its paths by D_D (date -> start=end).
        path = root / "data/done/fetch/baostock/stock_hist/20261204_20261204"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_pending_units_drops_done_and_skip_only(self, tmp_path):
        """Only done./skip. drop out; fail. and empty. stay pending for the wrapper."""
        root = tmp_path / "root"
        root.mkdir()
        base = self._done_dir(root)
        for name in ("done.AAA.json", "skip.BBB.json", "fail.CCC.json", "empty.DDD.json"):
            (base / name).write_text("{}", encoding="utf-8")
        _, rows = self._run_units(tmp_path, "\tAAA\n\tBBB\n\tCCC\n\tDDD\n")
        assert rows == ["\tCCC", "\tDDD"]

    def test_pending_units_keeps_everything_on_overwrite_or_no_prefilter(self, tmp_path):
        root = tmp_path / "root"
        root.mkdir()
        (self._done_dir(root) / "done.AAA.json").write_text("{}", encoding="utf-8")
        for overwrite, prefilter in [(1, 1), (0, 0)]:
            _, rows = self._run_units(
                tmp_path, "\tAAA\n\tBBB\n", overwrite=overwrite, prefilter=prefilter
            )
            assert rows == ["\tAAA", "\tBBB"]

    def test_pending_units_handles_date_and_symbol_dimensions(self, tmp_path):
        """Two dimensions resolve independently: only the finished unit drops out."""
        base = tmp_path / "root/data/done/fetch/baostock/stock_index_single/20261201"
        base.mkdir(parents=True)
        (base / "done.AAA.json").write_text("{}", encoding="utf-8")
        _, rows = self._run_units(
            tmp_path,
            "2026-12-01\tAAA\n2026-12-01\tBBB\n2026-12-04\tAAA\n",
            ftype="stock_index_single",
            date_spec="",
        )
        assert rows == ["2026-12-01\tBBB", "2026-12-04\tAAA"]

    def test_pending_units_falls_back_when_resolve_fails(self, tmp_path):
        """A resolve failure must keep the work, not silently skip it."""
        env = os.environ.copy()
        env["DARWIN_FETCHER_BIN"] = "/bin/false"
        _, rows = self._run_units(
            tmp_path, "\tAAA\n\tBBB\n", env=env
        )
        assert rows == ["\tAAA", "\tBBB"]


class TestInterruptNotify:
    """A killed batch must still tell the operator (old-fetch's stats cleanup)."""

    def test_on_signal_notifies_and_exits_130(self, tmp_path):
        marker = tmp_path / "sent.txt"
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "notify.sh"}"; '
            f'. "{SCRIPTS / "lib" / "stats.sh"}"; '
            'dfx::notify::send_result() { echo sent > "%s"; }; '
            'NOTIFY=1; dfx::stats::on_signal INT'
        ) % marker.as_posix()
        r = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=120)
        assert r.returncode == 130, r.stderr
        assert marker.read_text(encoding="utf-8").strip() == "sent"

    def test_on_signal_is_silent_without_notify(self, tmp_path):
        script = (
            f'. "{SCRIPTS / "lib" / "common.sh"}"; '
            f'. "{SCRIPTS / "lib" / "notify.sh"}"; '
            f'. "{SCRIPTS / "lib" / "stats.sh"}"; '
            'dfx::notify::send_result() { exit 9; }; '
            'NOTIFY=0; dfx::stats::on_signal TERM'
        )
        r = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=120)
        assert r.returncode == 130, r.stderr   # notify stub must not run

    def test_every_batch_registers_the_trap(self):
        for name in ("fetch_batch.sh", "clean_batch.sh", "select_batch.sh", "derive_batch.sh"):
            text = (SCRIPTS / name).read_text(encoding="utf-8")
            assert "dfx::stats::on_signal INT" in text, name
            assert "dfx::stats::on_signal TERM" in text, name


class TestRunReplay:
    """`*_wrapper.sh --run DONE_FILE` replays the checkpoint's cmd array."""

    WRAPPER = SCRIPTS / "fetch_wrapper.sh"

    def _done_record(self, tmp_path, env):
        r = run(self.WRAPPER, "--source", "baostock", "--type", "stock_daily",
                "--date", "2026-11-27", "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        return tmp_path / "data/done/fetch/baostock/stock_daily/20261127/done.20261127.json"

    def test_run_replays_fetch_unit(self, tmp_path, env):
        record = self._done_record(tmp_path, env)
        r = run(self.WRAPPER, "--run", record.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\tbaostock/stock_daily@2026-11-27" in r.stdout
        # The replay really re-fetched (--overwrite injected), not a gate hit.
        calls = (tmp_path / ".stub_calls").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 2

    def test_run_preserves_attempt_budget(self, tmp_path, env):
        """--run injects --overwrite, but must not reset the cumulative retry budget."""
        record = self._done_record(tmp_path, env)
        data = json.loads(record.read_text(encoding="utf-8"))
        data["attempts"] = 2
        record.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        r = run(self.WRAPPER, "--run", record.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        after = json.loads(record.read_text(encoding="utf-8"))
        assert after["attempts"] == 3

    def test_run_replays_legacy_done_record_with_plan_args(self, tmp_path, env):
        """Checkpoints written before B1 removal still replay despite --plan/--plan-item."""
        record = self._done_record(tmp_path, env)
        data = json.loads(record.read_text(encoding="utf-8"))
        data["cmd"][1:1] = [
            "--plan", "/tmp/gone/baostock.stock_daily.20261127.plan",
            "--plan-item", "AAA",
        ]
        record.write_text(json.dumps(data), encoding="utf-8", newline="\n")
        r = run(self.WRAPPER, "--run", record.as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert "WRAPPER_RESULT\t0\tdone.\tbaostock/stock_daily@2026-11-27" in r.stdout

    def test_run_accepts_root_relative_record(self, tmp_path, env):
        record = self._done_record(tmp_path, env)
        r = run(self.WRAPPER, "--run", record.relative_to(tmp_path).as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 0, r.stderr
        assert len((tmp_path / ".stub_calls").read_text(encoding="utf-8").splitlines()) == 2

    def test_run_missing_file_exits_2(self, tmp_path, env):
        r = run(self.WRAPPER, "--run", (tmp_path / "nope.json").as_posix(),
                "--root", tmp_path.as_posix(), env=env)
        assert r.returncode == 2

    def test_replay_helper_rejects_foreign_wrapper(self, tmp_path, env):
        record = self._done_record(tmp_path, env)
        r = run_bash_inline(
            f'dfx::done::replay_args "{record.as_posix()}" "" "clean_wrapper.sh"',
            env,
        )
        assert r.returncode == 1
        assert r.stdout.strip() == ""
