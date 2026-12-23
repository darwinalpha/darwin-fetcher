#!/usr/bin/env bash
#scripts/utils/repair_fetch.sh
# repair_fetch.sh - drive check_fetch's repair payload back into the pipeline.
#
# Architecture: check_fetch.py stays read-only. This script is the ONLY
# orchestrator: it runs the checker once, prints a summary unconditionally,
# and (only with --apply) applies the two repair kinds through the existing
# pipeline writers -- never by mutating done/raw directly.
#
#   backfill   raw parquet exists but its done record is missing. Verified
#              against the manifest, then written via dfx::done::write in this
#              same process (no SDK, no worker, no per-unit python/jq chain
#              beyond the single done write). A fetch-done event is emitted so
#              the clean queue sees it, exactly like a normal --run backfill.
#   retry_fail fail.* record present -> fetch_wrapper.sh --run <done-file>,
#              which replays the recorded argv, injects --overwrite and really
#              downloads. A resident fetch worker is started once for all such
#              units so the SDK login / config load is paid only once.
#
# --apply is required for any write. Without it the script is a pure report:
# it still runs the checker and prints the full summary + what would be done.
#
# Usage:
#   scripts/utils/repair_fetch.sh [--root DIR] [--apply] [--jobs N]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#                                 [--source SRC] [--type TYPE]
#                                 [--max-backfill N] [--max-retry N]
#                                 [--no-worker] [--dry-run]
#
# Options:
#   --root DIR          project root (cd here before resolving paths)
#   --apply             actually write records / re-fetch (default: report only)
#   --jobs N            checker parallel read workers (default 4)
#   --source SRC        restrict to one source (passed to the checker)
#   --type TYPE         restrict to one type (passed to the checker)
#   --max-backfill N    cap backfill units (default: unlimited)
#   --max-retry N       cap fail.* replay units (default: unlimited)
#   --no-worker         force one-shot fetch for fail replays
#   --dry-run           synonym of the default report-only mode (explicit)
#
# Exit codes: 0 reported/applied OK, 2 usage or checker failure.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/../lib"
# shellcheck source=../lib/common.sh
. "$LIB_DIR/common.sh"
# shellcheck source=../lib/done.sh
. "$LIB_DIR/done.sh"
# shellcheck source=../lib/events.sh
. "$LIB_DIR/events.sh"
# shellcheck source=../lib/worker.sh
. "$LIB_DIR/worker.sh"

ROOT=""; APPLY_FLAG=""; JOBS="4"; SOURCE=""; FTYPE=""; TEST_DIR=""
MAX_BACKFILL=""; MAX_RETRY=""; NO_WORKER_FLAG=""; DRY_RUN_FLAG=""
APPLY=0; NO_WORKER=0

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

dfx::cli::begin repair_fetch
dfx::cli::value repair_fetch root --into ROOT --help 'Project root'
dfx::cli::value repair_fetch test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::value repair_fetch jobs --into JOBS --help 'Checker parallel reads (default 4)'
dfx::cli::value repair_fetch source --into SOURCE --help 'Restrict to source'
dfx::cli::value repair_fetch type --into FTYPE --help 'Restrict to type'
dfx::cli::value repair_fetch max-backfill --into MAX_BACKFILL --help 'Cap backfill units'
dfx::cli::value repair_fetch max-retry --into MAX_RETRY --help 'Cap fail replay units'
dfx::cli::flag  repair_fetch apply --into APPLY_FLAG --help 'Apply repairs (default: report only)'
dfx::cli::flag  repair_fetch no-worker --into NO_WORKER_FLAG --help 'No resident fetch worker'
dfx::cli::flag  repair_fetch dry-run --into DRY_RUN_FLAG --help 'Explicit report-only mode'
dfx::cli::finish repair_fetch usage APPLY_FLAG NO_WORKER_FLAG DRY_RUN_FLAG -- "$@" || exit $?

# --test DIR (full isolation) and --root are mutually exclusive.
if [ -n "$TEST_DIR" ] && [ -n "$ROOT" ]; then
  dfx::log::error "--test and --root are mutually exclusive"
  usage
  exit 2
fi
if [ -n "$TEST_DIR" ]; then
  TEST_DIR="$(dfx::test::root "$TEST_DIR")" || exit 2
  ROOT="$TEST_DIR"
  dfx::test::export_env "$TEST_DIR"
else
  ROOT="$(cd "${ROOT:-$DFX_PROJECT_DIR}" && pwd)"
fi

dfx::cd_root "$ROOT" || exit 2
[ "$APPLY_FLAG" = true ] && APPLY=1
[ "$NO_WORKER_FLAG" = true ] && NO_WORKER=1

dfx::log::init --root "$ROOT" --name repair-fetch || true

CHECKER="${DFX_CHECKER_OVERRIDE:-$SCRIPT_DIR/check_fetch.py}"
WRAPPER="${DFX_WRAPPER_OVERRIDE:-$SCRIPT_DIR/../fetch_wrapper.sh}"
# common.sh presets DFX_PYTHON=python (a bare interpreter without our modules),
# so only honour the EXPLICIT DARWIN_FETCHER_PYTHON override here.
PY="${DARWIN_FETCHER_PYTHON:-}"
# Prefer the project venv: only that interpreter has darwin_shell +
# darwin_fetcher in a dev checkout. The container exports DARWIN_FETCHER_PYTHON
# to its system python, so the explicit setting still wins there.
if [ -z "$PY" ]; then
  # Probe both the data root (container/dev) and the script's project checkout
  # (dev with --root pointing at a temp fixture). SCRIPT_DIR is scripts/utils,
  # so the checkout root is two levels up.
  for venv in "$ROOT/.venv" "$SCRIPT_DIR/../../.venv"; do
    for candidate in "$venv/Scripts/python.exe" "$venv/bin/python"; do
      [ -x "$candidate" ] && { PY="$candidate"; break 2; }
    done
  done
fi
[ -n "$PY" ] || PY="$(command -v python3 || command -v python || true)"
[ -n "$PY" ] || { dfx::log::error "no python interpreter found"; exit 2; }
# The resident worker is spawned by start_stage using DARWIN_FETCHER_PYTHON.
# Pin it to the SAME interpreter that can import darwin_shell (the project's
# venv in dev); the container already sets it to the system python.
export DARWIN_FETCHER_PYTHON="$PY"

# ---- 1. one checker run; --json is the single source of truth -------------
CHECK_ARGS=(--root "$ROOT" --jobs "$JOBS" --json)
[ -n "$SOURCE" ] && CHECK_ARGS+=(--source "$SOURCE")
[ -n "$FTYPE" ] && CHECK_ARGS+=(--type "$FTYPE")

ERR_TMP="$ROOT/run/tmp/repair_fetch_checker.err"
mkdir -p "${ERR_TMP%/*}" || ERR_TMP="/dev/null"
REPORT="$("$PY" "$CHECKER" "${CHECK_ARGS[@]}" 2>"$ERR_TMP")"
checker_rc=$?
if [ "$checker_rc" -ne 0 ] && [ "$checker_rc" -ne 1 ]; then
  # 1 = structural mismatches found (expected, still a valid report)
  [ -s "$ERR_TMP" ] && cat "$ERR_TMP" >&2
  dfx::log::error "checker failed rc=$checker_rc"
  exit 2
fi
if ! printf '%s' "$REPORT" | jq -e 'type == "object"' >/dev/null 2>&1; then
  printf '%s\n' "$REPORT" >&2
  dfx::log::error "checker did not produce a JSON object"
  exit 2
fi

# ---- 2. unconditional summary (both report-only and --apply) -------------
printf '%s\n' "$REPORT" | jq -r '
  (.summary // [])[] |
    (.records // {}) as $r |
    "\(.source)/\(.type): done=\($r["done."]) empty=\($r["empty."]) " +
    "fail=\($r["fail."]) skip=\(($r["skip."] // 0) + ($r["processed."] // 0)) " +
    "done_no_raw=\(.done_no_raw) raw_no_done=\(.raw_no_done) " +
    "empty_with_raw=\(.empty_with_raw) suspicious_empty=\(.suspicious_empty)"
' >&2
backfill_total="$(printf '%s' "$REPORT" | jq '.repair.backfill | length')"
retry_total="$(printf '%s' "$REPORT" | jq '.repair.retry_fail | length')"
printf 'REPAIR backfill=%s retry_fail=%s\n' "$backfill_total" "$retry_total" >&2
if [ "$APPLY" -eq 0 ]; then
  dfx::log "report-only (pass --apply to write): backfill=$backfill_total retry_fail=$retry_total"
  exit 0
fi

# ---- 3. backfill: write done from manifest in THIS process ----------------
# Enumerate as NUL-delimited records so symbols containing spaces or tabs are
# safe. Fields: source,type,date_key,filename,data_path,manifest_path,status,rows
backfill_done=0; backfill_skip=0; backfill_fail=0
while IFS= read -r -d '' rec; do
  IFS=$'\t' read -r src typ date_key filename data_rel manifest_rel status rows <<< "$rec"
  [ -n "$filename" ] || continue
  if [ -n "$MAX_BACKFILL" ] && [ "$backfill_done" -ge "$MAX_BACKFILL" ]; then
    break
  fi
  case "$status" in
    success|empty) ;;
    *) backfill_skip=$((backfill_skip + 1)); continue ;;
  esac
  # A zero-row manifest with a live raw parquet is ambiguous: never convert it
  # into a done. record that would assert data which is not there.
  if [ "${rows:-0}" -le 0 ]; then
    backfill_skip=$((backfill_skip + 1))
    continue
  fi
  base="$ROOT/data/done/fetch/$src/$typ/$date_key"
  manifest_abs="$ROOT/$manifest_rel"
  started="$(dfx::now_iso)"
  if record_path="$(dfx::done::write "$base" "$filename" "done." "fetch" \
      "$src" "$typ" "$manifest_rel" "$manifest_abs" 0 "$started" "$started" \
      "[]" "$data_rel" 1)"; then
    backfill_done=$((backfill_done + 1))
    # Feed the clean queue exactly as a normal fetch backfill would.
    dfx::event::emit_done "$src/$typ@$date_key/$filename" "backfill" \
      "$record_path" "$manifest_abs" "$started" || true
  else
    backfill_fail=$((backfill_fail + 1))
  fi
done < <(printf '%s' "$REPORT" | jq -j '.repair.backfill[] |
  [.source,.type,.date_key,.filename,.data_path,.manifest_path,.status,(.rows|tostring)] | @tsv, "\u0000"')
dfx::log "BACKFILL done=$backfill_done skip=$backfill_skip fail=$backfill_fail"

# ---- 4. retry_fail: one resident worker, then wrapper --run per unit ------
retry_done=0; retry_fail_count=0
if [ "$retry_total" -gt 0 ]; then
  if [ "$NO_WORKER" -eq 0 ]; then
    WORKER_DIR="${DFX_WORKER_DIR:-${DFX_RUN_DIR:-$ROOT/run}/worker}"
    if dfx::worker::start_stage "repair_fetch" "$WORKER_DIR" \
        "darwin_fetcher.worker:handle" 500 1800 "darwin_fetcher.worker:shutdown"; then
      dfx::log "WORKER start repair_fetch (dir=$WORKER_DIR max_units=500)"
    else
      # Surface the worker server's own stderr (usually a bad interpreter or a
      # stale pid file) instead of silently degrading to one-shot.
      dfx::log::warn "WORKER start failed (dir=$WORKER_DIR py=$PY); replaying fail units one-shot"
      [ -f "$WORKER_DIR/repair_fetch.err" ] && tail -n 5 "$WORKER_DIR/repair_fetch.err" >&2
    fi
  fi
  while IFS= read -r -d '' rec; do
    IFS=$'\t' read -r src typ date_key filename done_rel <<< "$rec"
    [ -n "$done_rel" ] || continue
    if [ -n "$MAX_RETRY" ] && [ "$retry_done" -ge "$MAX_RETRY" ]; then
      break
    fi
    result="$(bash "$WRAPPER" --run "$ROOT/$done_rel" --root "$ROOT" 2>&1)"
    rc=$?
    if [ "$rc" -eq 0 ] || [ "$rc" -eq 6 ]; then
      retry_done=$((retry_done + 1))
    else
      retry_fail_count=$((retry_fail_count + 1))
      dfx::log::warn "RETRY FAIL $src/$typ@$date_key/$filename rc=$rc"
      printf '%s\n' "$result" >&2
    fi
  done < <(printf '%s' "$REPORT" | jq -j '.repair.retry_fail[] |
    [.source,.type,.date_key,.filename,.done_path] | @tsv, "\u0000"')
  dfx::worker::stop_stage
fi
dfx::log "RETRY ok=$retry_done fail=$retry_fail_count"

if [ "$backfill_fail" -gt 0 ] || [ "$retry_fail_count" -gt 0 ]; then
  exit 1
fi
exit 0
