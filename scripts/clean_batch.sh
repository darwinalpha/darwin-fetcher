#!/usr/bin/env bash
#scripts/clean_batch.sh
# clean_batch.sh - the orchestration tier of the clean stage.
#
# Scans the fetch done tree (data/done/fetch) with a stat-only mtime join
# (find -printf '%T@' + awk, no JSON parsing — scales to hundreds of
# thousands of records) and selects units that NEED cleaning (no clean
# checkpoint, or the checkpoint is older than the fetch record). Groups
# them by source and runs each group through the unified worker: sources
# in parallel, units within one source strictly serial.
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
#   clean_batch.sh --print-tasks   # print the selected task list and exit
# Modes:
#   (default)       clean stale units only (fresh checkpoints are skipped)
#   --all           ignore freshness, re-clean everything matched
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

SOURCE_SPEC=""; NO_SOURCE=""; TYPES_SPEC=""; NO_TYPES=""
DATES_SPEC=""; CLEAN_TYPE=""; LIMIT=""
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; ALL=0; DRY_RUN=0; CSV=0; PRINT_TASKS=0

usage() {
  grep '^#' "$0" | sed 's/^# \{0,1\}//' >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE_SPEC="$2"; shift 2 ;;
    --no-source) NO_SOURCE="$2"; shift 2 ;;
    --types) TYPES_SPEC="$2"; shift 2 ;;
    --no-types) NO_TYPES="$2"; shift 2 ;;
    --date) DATES_SPEC="$2"; shift 2 ;;
    --clean-type) CLEAN_TYPE="$2"; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --all) ALL=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    --print-tasks) PRINT_TASKS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

ROOT="$(cd "${ROOT:-.}" && pwd)"
WRAPPER="$SCRIPT_DIR/clean_wrapper.sh"

# Business logging: leveled + persisted under $ROOT/logs. --print-tasks stays
# stderr-only so pure selection writes nothing to disk.
if [ "$PRINT_TASKS" -eq 1 ]; then
  dfx::log::init --root "$ROOT" --name clean-batch --stderr-only || true
else
  dfx::log::init --root "$ROOT" --name clean-batch || true
fi

# ---- 1. pure scan: unit|source|fetch_done_rel ----
TASKS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
trap 'rm -f "$TASKS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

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
GROUP_COUNT=${#SOURCES[@]}
dfx::log "CLEAN-BATCH sources=[${SOURCES[*]}]: $UNITS units in $GROUP_COUNT group(s), jobs=$JOBS, mode=$([ "$ALL" -eq 1 ] && echo all || echo stale)"
[ "$UNITS" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# ---- 2. one serial group per source, groups run through worker_run ----
# skip codes 5 (no mapping / skipped) and 6 (fresh at wrapper time) are not
# failures; no max-failures so one broken unit cannot abort the sweep.
clean_unit_handler() {  # <task_id> <task_line>
  local task_id="$1" line="$2"
  local src rel extra_args=()
  IFS='|' read -r _ src rel <<< "$line"

  [ "$ALL" -eq 1 ]     && extra_args+=(--overwrite)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)
  [ "$CSV" -eq 1 ]     && extra_args+=(--csv)

  local out="$RESULTS_DIR/group.${src}.${task_id}.out"
  bash "$WRAPPER" --fetch-done "$rel" --root "$ROOT" \
    "${extra_args[@]}" > "$out" 2>&1
  local rc=$?

  if ! grep -a '^WRAPPER_RESULT' "$out" | tail -1 >> "$RESULTS_DIR/$src.agg"; then
    printf 'WRAPPER_RESULT\t-\t-\t%s\n' "$task_id" >> "$RESULTS_DIR/$src.agg"
  fi
  return "$rc"
}
export -f clean_unit_handler
export WRAPPER ROOT RESULTS_DIR ALL DRY_RUN CSV

run_group() {  # <source>
  local src="$1" group_file="$RESULTS_DIR/$src.tasks"
  : > "$RESULTS_DIR/$src.agg"
  grep -F "|$src|" "$TASKS_FILE" > "$group_file"
  declare -A STATS=()
  dfx::worker::run "$group_file" clean_unit_handler 1 STATS "5,6"
  local rc=$?
  dfx::log "WORKER source=$src total=${STATS[total]:-0} ok=${STATS[ok]:-0} skip=${STATS[skip]:-0} fail=${STATS[fail]:-0} rc=$rc"
}

GPID=0
for src in "${SOURCES[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do
    sleep 0.2
  done
  run_group "$src" &
done
wait

# ---- 3. aggregate: prefix buckets per source and overall ----
FAILS=0; DONE=0; EMPTY=0; SKIP=0; OTHER=0
declare -a FAILED_UNITS=()

for src in "${SOURCES[@]}"; do
  s_done=0; s_empty=0; s_skip=0; s_fail=0; s_other=0
  agg="$RESULTS_DIR/$src.agg"
  [ -f "$agg" ] || agg="/dev/null"
  while IFS=$'\t' read -r _ code prefix unit; do
    [ -n "$prefix" ] || { s_other=$((s_other + 1)); continue; }
    case "$prefix" in
      done.) s_done=$((s_done + 1)) ;;
      empty.) s_empty=$((s_empty + 1)) ;;
      skip.|processed) s_skip=$((s_skip + 1)) ;;
      fail.) s_fail=$((s_fail + 1)); FAILED_UNITS+=("$unit"); dfx::log::error "FAIL $unit" ;;
      *) s_other=$((s_other + 1)); FAILED_UNITS+=("$unit"); dfx::log::error "NO-RESULT $unit (exit=$code)" ;;
    esac
  done < "$agg"
  dfx::log "SUMMARY source=$src total=$((s_done + s_empty + s_skip + s_fail + s_other)) done=$s_done empty=$s_empty skip=$s_skip fail=$s_fail other=$s_other"
  DONE=$((DONE + s_done)); EMPTY=$((EMPTY + s_empty)); SKIP=$((SKIP + s_skip))
  FAILS=$((FAILS + s_fail)); OTHER=$((OTHER + s_other))
done

dfx::log "SUMMARY total=$UNITS done=$DONE empty=$EMPTY skip=$SKIP fail=$FAILS other=$OTHER"
if [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log::error "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
