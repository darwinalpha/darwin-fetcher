#!/usr/bin/env bash
#scripts/select_wrapper.sh
# select_wrapper.sh - the wrapper tier of the select stage (one unit).
#
# One unit = one (clean_type, trade_date) pair. Responsibilities mirror
# clean_wrapper.sh:
#   1. idempotence gate - skip units whose select checkpoint is still fresh
#      (input_latest_mtime == the max clean parquet mtime covering this date;
#      see lib/select_done.sh) and converge checkpoint mtimes
#   2. invoke python   - run `darwin-select` for exactly this (ct, date)
#   3. write checkpoint- a record that is a pure function of
#                        (exit code, SELECT_RESULT outputs), per select_done.sh
#
# The python tier never touches data/done. All coordination state lives here.
#
# Usage:
#   select_wrapper.sh --clean-type stk_ohlcv --date 20261127
#                     [--root DIR] [--overwrite] [--dry-run]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#
# Exit codes (python protocol passthrough):
#   0 ok | 5 skipped (no data for this date) | 6 already fresh |
#   1/2/3/4/7 failures | 130 interrupted
#
# The last stdout line is machine-readable (same marker shape as fetch/clean
# so the worker/aggregation tiers are stage-agnostic):
#   WRAPPER_RESULT <tab> <exit_code> <tab> <prefix-or-none> <tab> <unit_tag>

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"
# shellcheck source=lib/select_done.sh
. "$SCRIPT_DIR/lib/select_done.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"

# Select CLI invocation. Override with DARWIN_SELECT_BIN (tests use a stub).
if [ -z "${DARWIN_SELECT_BIN:-}" ]; then
  if command -v darwin-select >/dev/null 2>&1; then
    DARWIN_SELECT_BIN="darwin-select"
  else
    DARWIN_SELECT_BIN="$DFX_PYTHON -m darwin_fetcher.share.select"
  fi
  _DFX_SELECT_CUSTOM_BIN=0
else
  _DFX_SELECT_CUSTOM_BIN=1
fi

# Capture the invocation for the done record's cmd snapshot.
ORIG_SCRIPT="${BASH_SOURCE[0]}"
ORIG_ARGS=("$@")

usage() {
  cat >&2 <<'EOF'
usage: select_wrapper.sh --clean-type stk_ohlcv --date 20261127
                         [--root DIR] [--overwrite] [--dry-run]
       select_wrapper.sh --run DONE_FILE [--root DIR] [--dry-run]
EOF
}

CT=""; DATE=""; ROOT=""; OVERWRITE=0; DRY_RUN=0; NO_EQUIV=0; TEST_DIR=""

# --run: replay the argv stored in this wrapper's done record.
RUN_RECORD=""
_dfx_run_idx=0
for _dfx_arg in "$@"; do
  if [ "$_dfx_arg" = "--run" ]; then _dfx_run_idx=1; continue; fi
  if [ "$_dfx_run_idx" -eq 1 ]; then
    if [ -z "$RUN_RECORD" ]; then RUN_RECORD="$_dfx_arg"; fi
    _dfx_run_idx=0
  fi
done
if [ -n "$RUN_RECORD" ]; then
  _dfx_prev=""; _dfx_run_root=""; EXTRA=()
  for _dfx_arg in "$@"; do
    case "$_dfx_arg" in --dry-run) EXTRA+=("$_dfx_arg") ;; esac
    if [ "$_dfx_prev" = "--root" ]; then
      _dfx_run_root="$_dfx_arg"; EXTRA+=(--root "$_dfx_arg")
    fi
    _dfx_prev="$_dfx_arg"
  done
  mapfile -t REPLAY < <(dfx::done::replay_args "$RUN_RECORD" "$_dfx_run_root" select_wrapper.sh)
  [ "${#REPLAY[@]}" -gt 0 ] || { dfx::die "--run: no cmd in $RUN_RECORD" && exit 2; }
  exec bash "$ORIG_SCRIPT" "${REPLAY[@]}" "${EXTRA[@]}"
fi

dfx::cli::begin select_wrapper
dfx::cli::value select_wrapper clean-type --into CT --help 'Clean contract'
dfx::cli::value select_wrapper date --into DATE --help 'Run date'
dfx::cli::value select_wrapper root --into ROOT --help 'Project root'
dfx::cli::value select_wrapper test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  select_wrapper overwrite --into OVERWRITE_FLAG --help 'Force reselect'
dfx::cli::flag  select_wrapper dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  select_wrapper no-equivalence-check --into NO_EQUIV_FLAG --help 'Skip result comparison (always rewrite)'
dfx::cli::finish select_wrapper usage OVERWRITE_FLAG DRY_RUN_FLAG NO_EQUIV_FLAG -- "$@" || exit $?

[ -n "$CT" ] && [ -n "$DATE" ] || { usage; exit 2; }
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

ROOT="$(dfx::path::native "$ROOT")"
dfx::config::load_paths "$ROOT" || true
# D26: operate from the project root so all relative paths share one base.
dfx::cd_root "$ROOT" || true

# Business logging: leveled + persisted (DFX_LOG_FILE is inherited when the
# batch owns the run, so all units land in one file).
dfx::log::init --root "$ROOT" --name select-wrapper || true

# Compact YYYYMMDD; the python tier accepts both, but the done-tree coordinates
# and the mtime scan need the compact form.
DATE_COMPACT="${DATE//-/}"
UNIT_TAG="${CT}@${DATE_COMPACT}"
SELECT_BASE="$(printf '%s/%s' "$(dfx::path::join "$ROOT" "$DFX_SELECT_DONE_DIR")" "$DATE_COMPACT")"
FILENAME="$CT"

# ---- 1. freshness gate ----
# The batch's scan tier pre-filters on mtime; this gate is authoritative.
# input_latest_mtime = the max clean parquet mtime covering this date, read
# from the clean scan (one python call; the batch passes it through the env).
WANT_MTIME="${SELECT_INPUT_LATEST_MTIME:-}"
if [ "$OVERWRITE" -eq 1 ]; then
  dfx::select::clear "$SELECT_BASE" "$FILENAME"
elif dfx::select::is_fresh "$SELECT_BASE" "$FILENAME" "$WANT_MTIME"; then
  # Converge mtimes so the batch mtime scan stops re-selecting this unit
  # after an idempotent re-write (content identical, mtime newer).
  for p in "$SELECT_BASE/done.$FILENAME.json" "$SELECT_BASE/empty.$FILENAME.json" \
           "$SELECT_BASE/skip.$FILENAME.json"; do
    [ -e "$p" ] && touch "$p" 2>/dev/null || true
  done
  dfx::log "SKIP ${UNIT_TAG}: select checkpoint fresh"
  echo -e "WRAPPER_RESULT\t6\tprocessed\t${UNIT_TAG}"
  exit 6
fi

# ---- 2. invoke the python tier ----
# The wrapper owns the decision to select; stale re-runs must replace the
# previous outputs, so --overwrite is always passed past the gate.
select_args=(--clean-type "$CT" --date "$DATE_COMPACT" --root "$ROOT" --overwrite)
[ "$NO_EQUIV" = 1 ] && select_args+=(--no-equivalence-check)
[ "$DRY_RUN" -eq 1 ] && select_args+=(--check)

STARTED_AT="$(dfx::now_iso)"
dfx::log "RUN select ${UNIT_TAG}"
set +e
if [ "$_DFX_SELECT_CUSTOM_BIN" -eq 0 ] && [ -n "${DFX_WORKER_DIR:-}" ] && [ -n "${DFX_WORKER_NAME:-}" ]; then
  native_root="$(dfx::worker::native_path "$ROOT")"
  payload="select|${CT}|${DATE_COMPACT}|${native_root}|1|${DRY_RUN}|${NO_EQUIV}|"
  if dfx::worker::stage_request "$payload" "${DFX_WORKER_TIMEOUT:-900}" EXIT_CODE SELECT_OUT; then
    :
  else
    dfx::log::warn "WORKER ${UNIT_TAG}: select request failed, falling back"
    SELECT_OUT="$($DARWIN_SELECT_BIN "${select_args[@]}" 2>/dev/null)"
    EXIT_CODE=$?
  fi
else
  SELECT_OUT="$($DARWIN_SELECT_BIN "${select_args[@]}" 2>/dev/null)"
  EXIT_CODE=$?
fi
set -e
FINISHED_AT="$(dfx::now_iso)"

# ---- 3. checkpoint: pure function of (exit code, SELECT_RESULT) ----
RESULT_LINE="$(printf '%s\n' "$SELECT_OUT" | grep -a '^SELECT_RESULT' | tail -1 || true)"
RC_OUT=""; UNIT_OUT=""; OUTPUTS_JSON="-"
if [ -n "$RESULT_LINE" ]; then
  IFS=$'\t' read -r _ RC_OUT UNIT_OUT OUTPUTS_JSON <<< "$RESULT_LINE"
fi

PREFIX=""
REBUILT=0
case "$EXIT_CODE" in
  0)
    if [ "$RC_OUT" != "0" ]; then
      # Exit 0 without a parsable SELECT_RESULT line: broken contract.
      dfx::log::error "${UNIT_TAG}: exit 0 without a SELECT_RESULT line"
      PREFIX="fail."
      OUTPUTS_JSON="-"
    else
      ROWS="$(dfx::stage_done::sum_outputs_rows "$OUTPUTS_JSON")"
      PREFIX="$(dfx::done::prefix_for_exit 0 "$ROWS")"
    fi
    ;;
  5)
    PREFIX="skip."
    ;;
  130)
    PREFIX=""   # interrupted: no record
    ;;
  *)
    PREFIX="fail."
    ;;
esac

if [ -n "$PREFIX" ] && [ "$DRY_RUN" -eq 0 ]; then
  CMD_JSON="$(dfx::done::command_json "$ORIG_SCRIPT" "${ORIG_ARGS[@]}")"
  CMD_JSON="${CMD_JSON:-[]}"
  RECORD_PATH="$(dfx::select::write "$SELECT_BASE" "$FILENAME" "$PREFIX" "$UNIT_TAG" \
    "$DATE_COMPACT" "$CT" "$WANT_MTIME" \
    "$EXIT_CODE" "$STARTED_AT" "$FINISHED_AT" \
    "$OUTPUTS_JSON" "$CMD_JSON" "$REBUILT")"
  dfx::log "SELECT-DONE ${UNIT_TAG}: ${PREFIX}"
fi

echo -e "WRAPPER_RESULT\t${EXIT_CODE}\t${PREFIX:-none}\t${UNIT_TAG}"
exit "$EXIT_CODE"
