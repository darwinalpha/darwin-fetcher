#!/usr/bin/env bash
#scripts/clean_batch.sh
# clean_batch.sh - the orchestration tier of the clean stage.
#
# Scans the fetch done tree (data/done/fetch) with a stat-only mtime join
# (find -printf '%T@' + awk, no JSON parsing — scales to hundreds of
# thousands of records) and selects units that NEED cleaning (no clean
# checkpoint, or the checkpoint is older than the fetch record). The flat
# unit list runs through the unified worker with GLOBAL bounded concurrency
# (old-fetch semantics): --jobs is the total number of parallel units, not
# a number of per-source serial groups.
# Contract/rule changes are NOT detected by freshness (hash-only gate) or
# by the mtime scan — re-drive them with --all — see lib/clean_done.sh.
#
# Two invocation paths converge on clean_wrapper.sh:
#   - this batch: reconciliation sweep, guarantees eventual coverage
#   - utils/clean_consumer.sh: low-latency trigger from fetch-done events
#
# Usage:
#   clean_batch.sh [--source S1,S2] [--no-source S3,S4]
#                  [--types T1,T2] [--no-types T3,T4]     # fetch types
#                  [--date 20261127,...]                  # date_key match
#                  [--clean-type stk_ohlcv]               # units mapped to it
#                  [--limit N]                            # first N per (source, type)
#                  [--jobs N] [--root DIR] [--csv]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   clean_batch.sh --print-tasks   # print the selected task list and exit
# Modes:
#   (default)       clean stale units only (fresh checkpoints are skipped)
#   --all           ignore freshness, re-clean everything matched
#   --notify          send WeCom notification (needs WX_ROBOT_KEY)
#   --dry-run       pass through to the wrapper tier (python --check)
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"
# shellcheck source=lib/clean_done.sh
. "$SCRIPT_DIR/lib/clean_done.sh"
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

SOURCE_SPEC=""; NO_SOURCE=""; TYPES_SPEC=""; NO_TYPES=""
DATES_SPEC=""; CLEAN_TYPE=""; LIMIT=""
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; ALL=0; DRY_RUN=0; CSV=0; PRINT_TASKS=0; TEST_DIR=""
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

dfx::cli::begin clean_batch
dfx::cli::value clean_batch source --into SOURCE_SPEC --help 'Source whitelist'
dfx::cli::value clean_batch no-source --into NO_SOURCE --help 'Source blacklist'
dfx::cli::value clean_batch types --into TYPES_SPEC --help 'Type whitelist'
dfx::cli::value clean_batch no-types --into NO_TYPES --help 'Type blacklist'
dfx::cli::value clean_batch date --into DATES_SPEC --help 'Run dates'
dfx::cli::value clean_batch clean-type --into CLEAN_TYPE --help 'Clean contract filter'
dfx::cli::value clean_batch limit --into LIMIT --help 'Unit cap'
dfx::cli::value clean_batch jobs --into JOBS --help 'Parallel source groups'
dfx::cli::value clean_batch root --into ROOT --help 'Project root'
dfx::cli::value clean_batch test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  clean_batch no-worker --into NO_WORKER_FLAG --help 'Disable the resident python worker'
dfx::cli::value clean_batch worker-handler --into WORKER_HANDLER --help 'Worker handler module:function'
dfx::cli::value clean_batch worker-max-units --into WORKER_MAX_UNITS --help 'Recycle worker after N requests'
dfx::cli::value clean_batch worker-max-age --into WORKER_MAX_AGE --help 'Recycle worker after S seconds'
dfx::cli::flag  clean_batch all --into ALL_FLAG --help 'Ignore freshness'
dfx::cli::flag  clean_batch dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  clean_batch csv --into CSV_FLAG --help 'Write CSV alongside parquet'
dfx::cli::flag  clean_batch print-tasks --into PRINT_TASKS_FLAG --help 'Print task rows and exit'
dfx::cli::flag  clean_batch notify --into NOTIFY_FLAG --help 'Send WeCom notification'
dfx::cli::finish clean_batch usage NOTIFY_FLAG NO_WORKER_FLAG ALL_FLAG DRY_RUN_FLAG CSV_FLAG PRINT_TASKS_FLAG -- "$@" || exit $?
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

# Git Bash hands /d/... paths to Windows Python, which reads them as D:\d\....
ROOT="$(dfx::path::native "$ROOT")"
dfx::config::load_paths "$ROOT" || true
WRAPPER="$SCRIPT_DIR/clean_wrapper.sh"

# Business logging: leveled + persisted under $DFX_RUN_DIR/logs. --print-tasks stays
# stderr-only so pure selection writes nothing to disk.
if [ "$PRINT_TASKS" -eq 1 ]; then
  dfx::log::init --root "$ROOT" --name clean-batch --stderr-only || true
else
  dfx::log::init --root "$ROOT" --name clean-batch || true
fi

# ---- 1. pure scan: unit|source|fetch_done_rel ----
TASKS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
trap 'dfx::worker::stop_stage; rm -f "$TASKS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

dfx::clean::expand "$ROOT" "$ALL" "$SOURCE_SPEC" "$NO_SOURCE" \
  "$TYPES_SPEC" "$NO_TYPES" "$DATES_SPEC" "$CLEAN_TYPE" "$LIMIT" \
  > "$TASKS_FILE" || exit 2

if [ "$PRINT_TASKS" -eq 1 ]; then
  cat "$TASKS_FILE"
  exit 0
fi

UNITS=0
while IFS= read -r line; do
  [ -n "$line" ] && UNITS=$((UNITS + 1))
done < "$TASKS_FILE"

# shellcheck disable=SC2206  # word splitting is intentional here
SOURCES=($(cut -d'|' -f2 "$TASKS_FILE" | sort -u))
dfx::log "CLEAN-BATCH sources=[${SOURCES[*]}]: $UNITS units, flat jobs=$JOBS, mode=$([ "$ALL" -eq 1 ] && echo all || echo stale)"
[ "$UNITS" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# ---- 2. flat global worker: all units share one bounded pool (old-fetch) ----
# skip codes 5 (no mapping / skipped) and 6 (fresh at wrapper time) are not
# failures; no max-failures so one broken unit cannot abort the sweep.
clean_unit_handler() {  # <task_id> <task_line>
  local task_id="$1" line="$2"
  local unit src rel extra_args=()
  IFS='|' read -r unit src rel <<< "$line"

  [ "$ALL" -eq 1 ]     && extra_args+=(--overwrite)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)
  [ "$CSV" -eq 1 ]     && extra_args+=(--csv)

  # Per-unit output + metadata sidecar: no shared aggregate file, so parallel
  # workers can never interleave results. The main tier aggregates after wait.
  local out="$RESULTS_DIR/unit.${task_id}.out"
  printf '%s|%s\n' "$src" "$unit" > "$RESULTS_DIR/unit.${task_id}.meta"
  bash "$WRAPPER" --fetch-done "$rel" --root "$ROOT" \
    "${extra_args[@]}" > "$out" 2>&1
  return $?
}
export -f clean_unit_handler
export WRAPPER ROOT RESULTS_DIR ALL DRY_RUN CSV

if [ "$WORKER" -eq 1 ] && [ -z "${DARWIN_CLEAN_BIN:-}" ]; then
  WORKER_DIR="${WORKER_DIR:-${DFX_WORKER_DIR:-${DFX_RUN_DIR:-$ROOT/run}/worker}}"
  if dfx::worker::start_stage "clean.$$" "$WORKER_DIR" "$WORKER_HANDLER" \
      "$WORKER_MAX_UNITS" "$WORKER_MAX_AGE"; then
    dfx::log "WORKER start clean.$$ (dir=$WORKER_DIR max_units=$WORKER_MAX_UNITS max_age=${WORKER_MAX_AGE}s)"
  else
    dfx::log::warn "WORKER start failed for clean: falling back to one process per unit"
  fi
fi

declare -A STATS=()
dfx::worker::run "$TASKS_FILE" clean_unit_handler "$JOBS" STATS "5,6"
WORKER_RC=$?
dfx::worker::stop_stage
dfx::log "WORKER total=${STATS[total]:-0} ok=${STATS[ok]:-0} skip=${STATS[skip]:-0} fail=${STATS[fail]:-0} rc=$WORKER_RC"

# ---- 3. aggregate: prefix buckets per source and overall ----
FAILS=0; DONE=0; EMPTY=0; SKIP=0; OTHER=0
declare -a FAILED_UNITS=()
declare -A S_DONE=() S_EMPTY=() S_SKIP=() S_FAIL=() S_OTHER=()

for meta in "$RESULTS_DIR"/unit.*.meta; do
  [ -f "$meta" ] || continue
  unit_src="" unit_tag="" code="" prefix=""
  IFS='|' read -r unit_src unit_tag < "$meta"
  [ -n "$unit_src" ] || continue
  out="${meta%.meta}.out"
  # Capture the grep output first, then parse; a unit that crashed without a
  # WRAPPER_RESULT line still counts as `other` instead of disappearing.
  wres="$(grep -a '^WRAPPER_RESULT' "$out" | tail -1 || true)"
  if [ -n "$wres" ]; then
    IFS=$'\t' read -r _wr code prefix wr_tag <<< "$wres"
    [ -n "$wr_tag" ] && [ "$wr_tag" != "-" ] && unit_tag="$wr_tag"
  fi
  case "$prefix" in
    done.)
      DONE=$((DONE + 1))
      S_DONE["$unit_src"]=$(( ${S_DONE["$unit_src"]:-0} + 1 ))
      ;;
    empty.)
      EMPTY=$((EMPTY + 1))
      S_EMPTY["$unit_src"]=$(( ${S_EMPTY["$unit_src"]:-0} + 1 ))
      ;;
    skip.|processed)
      SKIP=$((SKIP + 1))
      S_SKIP["$unit_src"]=$(( ${S_SKIP["$unit_src"]:-0} + 1 ))
      ;;
    fail.)
      FAILS=$((FAILS + 1))
      S_FAIL["$unit_src"]=$(( ${S_FAIL["$unit_src"]:-0} + 1 ))
      FAILED_UNITS+=("$unit_tag"); dfx::log::error "FAIL $unit_tag"
      ;;
    *)
      OTHER=$((OTHER + 1))
      S_OTHER["$unit_src"]=$(( ${S_OTHER["$unit_src"]:-0} + 1 ))
      FAILED_UNITS+=("$unit_tag"); dfx::log::error "NO-RESULT $unit_tag (exit=$code)"
      ;;
  esac
done

for src in "${SOURCES[@]}"; do
  d=${S_DONE["$src"]:-0}; e=${S_EMPTY["$src"]:-0}; s=${S_SKIP["$src"]:-0}
  f=${S_FAIL["$src"]:-0}; o=${S_OTHER["$src"]:-0}
  dfx::log "SUMMARY source=$src total=$((d + e + s + f + o)) done=$d empty=$e skip=$s fail=$f other=$o"
done

dfx::stats::summary "" "$UNITS" "$DONE" "$EMPTY" "$SKIP" "$FAILS" "$OTHER"
[ "${NOTIFY:-0}" = 1 ] && dfx::notify::send_result || true
if [ "$WORKER_RC" -ne 0 ] || [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log::error "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
