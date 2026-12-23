#!/usr/bin/env bash
#scripts/derive_batch.sh
# derive_batch.sh - the orchestration tier of the derive stage.
#
# Scans the mounted derive contracts (derive_deps_scan.py) joined against
# data/done/select and data/done/derive (derive_task_scan.py), then runs
# stale derived (date, ct) units through derive_wrapper.sh. A unit's
# freshness mtime is the max select-output mtime across its contract's
# depends_on (lag 0 = same date, lag 1 = previous trade date via the
# calendar). DAG dependencies mean derive runs SERIALLY: a derived ct can
# depend on another derived ct's fresh output, so ordering inside one pass is
# not parallelizable without a real scheduler.
#
# Filters: --clean-type / --date (comma list) / --start-date / --end-date;
# --limit truncates to the latest N dates per ct.
#
# Usage:
#   derive_batch.sh [--clean-type stk_close] [--date 20261202,...]
#                   [--start-date D] [--end-date D]
#                   [--limit N] [--root DIR]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   derive_batch.sh --print-tasks   # print the derive task list and exit
#   derive_batch.sh --check         # print the diff set (human) and exit
# Modes:
#   (default)       run stale units only (fresh checkpoints are skipped)
#   --all           ignore done records, re-derive everything matched
#   --notify          send WeCom notification (needs WX_ROBOT_KEY)
#   --dry-run       pass through to the wrapper tier (python --check)
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed,
# 2 argument error.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"
# shellcheck source=lib/stats.sh
. "$SCRIPT_DIR/lib/stats.sh"
# Interrupt/terminate must still reach the operator (a killed cron run that
# says nothing is indistinguishable from a silent failure).
trap 'dfx::stats::on_signal INT' INT
trap 'dfx::stats::on_signal TERM' TERM
# shellcheck source=lib/notify.sh
. "$SCRIPT_DIR/lib/notify.sh"

CLEAN_TYPES=""; DATES_SPEC=""; START_DATE=""; END_DATE=""; LIMIT=""
ROOT=""; ALL=0; DRY_RUN=0; PRINT_TASKS=0; CHECK=0; TEST_DIR=""
WORKER=1; NO_WORKER=0; NO_WORKER_FLAG=0
WORKER_MAX_UNITS="${WORKER_MAX_UNITS:-500}"
WORKER_MAX_AGE="${WORKER_MAX_AGE:-1800}"
WORKER_HANDLER="${WORKER_HANDLER:-darwin_fetcher.worker_stages:handle}"
WORKER_DIR=""

usage() {
  # Only the leading comment block is the user-facing help; inline comments
  # further down are implementation notes and must not leak into it.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

NO_EQUIV=0

dfx::cli::begin derive_batch
dfx::cli::value derive_batch clean-type --into CLEAN_TYPES --help 'Clean contract filter'
dfx::cli::value derive_batch date --into DATES_SPEC --help 'Run dates'
dfx::cli::value derive_batch start-date --into START_DATE --help 'Range start'
dfx::cli::value derive_batch end-date --into END_DATE --help 'Range end'
dfx::cli::value derive_batch limit --into LIMIT --help 'Unit cap'
dfx::cli::value derive_batch root --into ROOT --help 'Project root'
dfx::cli::value derive_batch test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  derive_batch no-worker --into NO_WORKER_FLAG --help 'Disable the resident python worker'
dfx::cli::value derive_batch worker-handler --into WORKER_HANDLER --help 'Worker handler module:function'
dfx::cli::value derive_batch worker-max-units --into WORKER_MAX_UNITS --help 'Recycle worker after N requests'
dfx::cli::value derive_batch worker-max-age --into WORKER_MAX_AGE --help 'Recycle worker after S seconds'
dfx::cli::flag  derive_batch all --into ALL_FLAG --help 'Rederive fresh units'
dfx::cli::flag  derive_batch dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  derive_batch print-tasks --into PRINT_TASKS_FLAG --help 'Print task rows and exit'
dfx::cli::flag  derive_batch check --into CHECK_FLAG --help 'Print diff set only'
dfx::cli::flag  derive_batch notify --into NOTIFY_FLAG --help 'Send WeCom notification'
dfx::cli::flag  derive_batch no-equivalence-check --into NO_EQUIV_FLAG --help 'Skip result comparison (always rewrite)'
dfx::cli::finish derive_batch usage NOTIFY_FLAG NO_WORKER_FLAG ALL_FLAG DRY_RUN_FLAG PRINT_TASKS_FLAG CHECK_FLAG NO_EQUIV_FLAG -- "$@" || exit $?
[ "$NO_WORKER" = 1 ] && WORKER=0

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
  ROOT="$(cd "${ROOT:-.}" && pwd)"
fi

# Git Bash hands /d/... paths to Windows Python, which resolves them as
# D:\d\... -- remap to the native D:/... form (same rule as done.sh).
ROOT="$(dfx::path::native "$ROOT")"
# mktemp under a Windows TMPDIR gives the host safe-delete hook an embedded
# drive prefix to choke on; force the POSIX scratch dir (same fix as
# slice_hist.sh's SLICE_SCRATCH_DIR).
export TMPDIR="${DARWIN_SH_TMPDIR:-/tmp}"
dfx::config::load_paths "$ROOT" || true
WRAPPER="$SCRIPT_DIR/derive_wrapper.sh"
TASK_SCAN="$SCRIPT_DIR/utils/derive_task_scan.py"

# Business logging: --print-tasks/--check stay stderr-only so a pure scan
# writes nothing to disk.
if [ "$PRINT_TASKS" -eq 1 ] || [ "$CHECK" -eq 1 ]; then
  dfx::log::init --root "$ROOT" --name derive-batch --stderr-only || true
else
  dfx::log::init --root "$ROOT" --name derive-batch || true
fi

[ -f "$WRAPPER" ] || { dfx::log::error "wrapper not found: $WRAPPER"; exit 2; }
[ -f "$TASK_SCAN" ] || { dfx::log::error "derive task scan not found: $TASK_SCAN"; exit 2; }

# Run the derive task scan -> TSV on stdout ("date\tct\tmax_dep_mtime").
# Pure function of the select done tree, the derive done tree and the
# mounted derive contracts, plus the batch filters.
dfx::derive::scan() {
  local scan_args=(--base-dir "${DFX_SELECT_DONE_DIR:-${ROOT}/data/done/select}"
                   --derive-base-dir "${DFX_DERIVE_DONE_DIR:-${ROOT}/data/done/derive}")
  [ -n "$CLEAN_TYPES" ] && scan_args+=(--clean-type "$CLEAN_TYPES")
  [ -n "$DATES_SPEC" ]  && scan_args+=(--date "$DATES_SPEC")
  [ -n "$START_DATE" ]  && scan_args+=(--start-date "$START_DATE")
  [ -n "$END_DATE" ]    && scan_args+=(--end-date "$END_DATE")
  [ -n "$LIMIT" ]       && scan_args+=(--limit "$LIMIT")
  [ "$ALL" -eq 1 ]      && scan_args+=(--all)
  "$DFX_PYTHON" "$TASK_SCAN" "${scan_args[@]}" 2>/dev/null
}

if [ "$PRINT_TASKS" -eq 1 ]; then
  dfx::derive::scan
  exit 0
fi

TASKS_FILE="$(mktemp)"
trap 'dfx::worker::stop_stage; rm -f "$TASKS_FILE"' EXIT

if ! dfx::derive::scan > "$TASKS_FILE"; then
  dfx::log::error "derive task scan failed"
  exit 2
fi

UNITS=0
while IFS= read -r line; do
  [ -n "$line" ] && UNITS=$((UNITS + 1))
done < "$TASKS_FILE"

if [ "$CHECK" -eq 1 ]; then
  if [ "$UNITS" -eq 0 ]; then
    dfx::log "derive diff set: (empty)"
  else
    dfx::log "derive diff set: $UNITS (date, ct)"
    awk -F'\t' '{ printf "  %s  %s  %s\n", $1, $2, $3 }' "$TASKS_FILE"
  fi
  exit 0
fi

if [ "$UNITS" -eq 0 ]; then
  dfx::log "derive: nothing to do"
  exit 0
fi

dfx::log "DERIVE-BATCH: $UNITS units, serial (DAG order), mode=$([ "$ALL" -eq 1 ] && echo all || echo stale)"

if [ "$WORKER" -eq 1 ] && [ -z "${DARWIN_SELECT_BIN:-}" ]; then
  WORKER_DIR="${WORKER_DIR:-${DFX_WORKER_DIR:-${DFX_RUN_DIR:-$ROOT/run}/worker}}"
  if dfx::worker::start_stage "derive.$$" "$WORKER_DIR" "$WORKER_HANDLER" \
      "$WORKER_MAX_UNITS" "$WORKER_MAX_AGE"; then
    dfx::log "WORKER start derive.$$ (dir=$WORKER_DIR max_units=$WORKER_MAX_UNITS max_age=${WORKER_MAX_AGE}s)"
  else
    dfx::log::warn "WORKER start failed for derive: falling back to one process per unit"
  fi
fi

# Serial by design: a derived ct can depend on another derived ct's output
# (second-order factors), so units must land in dependency order; the scan's
# ct-ASC sort is the weak topological order for one-level DAGs.
OK=0; SKIP=0; FAIL=0; IDX=0
while IFS= read -r line; do
  [ -n "$line" ] || continue
  IDX=$((IDX + 1))
  IFS=$'\t' read -r d ct m <<< "$line"
  # Python's print() on Windows emits CRLF into the piped TSV; the trailing CR
  # lands in $m and jq >= 1.8 rejects "1700000000\r" as a number (1.7 tolerated
  # it). Strip it at the read boundary so mtime stays version-independent.
  m="${m%$'\r'}"
  local_extra_args=()
  [ "$ALL" -eq 1 ]     && local_extra_args+=(--overwrite)
  [ "$DRY_RUN" -eq 1 ] && local_extra_args+=(--dry-run)
  [ "$NO_EQUIV" = 1 ] && local_extra_args+=(--no-equivalence-check)
  dfx::log "RUN [$IDX/$UNITS] derive ${ct}@${d} (deps_mtime=$m)"
  set +e
  DEPS_LATEST_MTIME="$m" \
    bash "$WRAPPER" --clean-type "$ct" --date "$d" --root "$ROOT" \
    "${local_extra_args[@]}"
  rc=$?
  set -e
  case "$rc" in
    0) OK=$((OK + 1)) ;;
    5|6) SKIP=$((SKIP + 1)) ;;
    130) dfx::log::warn "INTERRUPT derive ${ct}@${d}: stopping the derive pass"; break ;;
    *) FAIL=$((FAIL + 1)); dfx::log::error "FAIL derive ${ct}@${d} (exit=$rc)" ;;
  esac
done < "$TASKS_FILE"
dfx::worker::stop_stage

dfx::log "SUMMARY (derive) total=$UNITS ok=$OK skip=$SKIP fail=$FAIL"
# derive's legacy line uses `ok=` and omits empty/other; keep the text, record
# the same numbers under the shared dimensions for --notify.
dfx::stats::record_only "$UNITS" "$OK" 0 "$SKIP" "$FAIL" 0
[ "${NOTIFY:-0}" = 1 ] && dfx::notify::send_result || true
[ "$FAIL" -gt 0 ] && exit 1
exit 0
