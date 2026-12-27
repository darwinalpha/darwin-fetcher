#!/usr/bin/env bash
#scripts/fetch_wrapper.sh
# fetch_wrapper.sh - the wrapper tier of the darwin-fetcher pipeline.
#
# One unit = one (source, type, date) for cross-section types or one
# (source, type, symbol, start, end) for loop/hist types. Responsibilities:
#   1. checkpoint gate  - skip units already marked done./empty./skip.
#   2. invoke python    - run `darwin-fetch` for exactly this unit
#   3. write checkpoint - a record that is a pure function of
#                         (exit code, manifest), per done-contract.md D19
#
# The python tier is stateless: it never touches data/done. All coordination
# state lives here.
#
# Usage:
#   fetch_wrapper.sh --source baostock --type stock_daily --date 2026-11-27 \
#                    [--root DIR] [--overwrite] [--dry-run] [--csv] [--sleep SEC]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   fetch_wrapper.sh --source tushare --type stock_hist --symbol 600000.SH \
#                    --start-date 2026-01-01 --end-date 2026-01-31 [--root DIR]
#   fetch_wrapper.sh --run data/done/fetch/{src}/{type}/{dk}/done.{fn}.json
#                    [--root DIR] [--dry-run] [--csv] [--sleep SEC]
# --sleep SEC overrides the configured rate_limit.interval in the python tier;
# when omitted, python applies type -> source -> common -> default interval.
#
# Exit codes (python protocol passthrough):
#   0 ok | 5 skipped | 6 already processed (checkpoint hit or idempotent
#   backfill) | 1/2/3/4/7 failures | 130 interrupted
#   8 locked: another process owns this unit (nothing written, retry later)
#
# The last stdout line is a machine-readable summary:
#   WRAPPER_RESULT <tab> <exit_code> <tab> <prefix-or-none> <tab> <unit_tag>

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"
# shellcheck source=lib/events.sh
. "$SCRIPT_DIR/lib/events.sh"

# Capture the invocation before option parsing shifts it away. The done
# record stores this argv so a batch can reproduce the exact wrapper call.
ORIG_SCRIPT="${BASH_SOURCE[0]}"
ORIG_ARGS=("$@")

usage() {
  cat >&2 <<'EOF'
usage: fetch_wrapper.sh --source SRC --type TYPE [--date DATE |
         --symbol SY --start-date D1 --end-date D2 |
         --date DATE --symbol SY |
         --date DATE --board-code BK]
         [--root DIR] [--overwrite] [--dry-run] [--csv] [--sleep SEC]
       fetch_wrapper.sh --run DONE_FILE [--root DIR] [--dry-run] [--csv] [--sleep SEC]
EOF
}

SOURCE=""; FTYPE=""; DATE=""; SYMBOL=""; START=""; END=""; BOARD=""
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0; TEST_DIR=""; SLEEP=""

# --run <done-file>: replay the exact wrapper argv stored in the checkpoint.
# Handled before dfx::cli so the replayed --source/--type/--date/... are parsed
# by the normal path below (one code path, identical checkpoint semantics).
# --overwrite is injected by the helper so the unit really re-runs.
RUN_RECORD=""; RUN_ROOT=""
_dfx_run_idx=0
for _dfx_arg in "$@"; do
  if [ "$_dfx_arg" = "--run" ]; then
    _dfx_run_idx=$((_dfx_run_idx + 1))
    continue
  fi
  if [ "$_dfx_run_idx" -gt 0 ]; then
    if [ -z "$RUN_RECORD" ]; then RUN_RECORD="$_dfx_arg"; fi
    _dfx_run_idx=0
  fi
done
if [ -n "$RUN_RECORD" ]; then
  # --run injects --overwrite, which clears the checkpoint before the replay
  # writes a new one. Carry the original attempts across that clear so a
  # repair_fetch replay consumes the SAME cumulative retry budget as a batch
  # run instead of silently resetting it to 1.
  case "$(basename "$RUN_RECORD")" in
    *.json)
      _dfx_jq="$(dfx::done::jq_bin)"
      _dfx_attempts="$("$_dfx_jq" -r '.attempts // empty' "$RUN_RECORD" 2>/dev/null || true)"
      case "$_dfx_attempts" in
        ''|*[!0-9]*) unset DFX_REPLAY_ATTEMPTS ;;
        *) export DFX_REPLAY_ATTEMPTS="$_dfx_attempts" ;;
      esac
      ;;
  esac
  # Extract --root from the original argv (replayed --root is overridden).
  _dfx_prev=""
  for _dfx_arg in "$@"; do
    if [ "$_dfx_prev" = "--root" ]; then RUN_ROOT="$_dfx_arg"; fi
    _dfx_prev="$_dfx_arg"
  done
  mapfile -t REPLAY < <(dfx::done::replay_args "$RUN_RECORD" "$RUN_ROOT" fetch_wrapper.sh)
  # Checkpoints written before B1 removal may still carry --plan/--plan-item,
  # pointing at a temporary plan file that no longer exists. Drop them so old
  # records stay replayable; resolve now goes through the resident worker.
  _dfx_replay_clean=()
  _dfx_skip_value=0
  for _dfx_arg in "${REPLAY[@]:-}"; do
    if [ "$_dfx_skip_value" -eq 1 ]; then
      _dfx_skip_value=0
      continue
    fi
    case "$_dfx_arg" in
      --plan|--plan-item) _dfx_skip_value=1; continue ;;
    esac
    _dfx_replay_clean+=("$_dfx_arg")
  done
  if [ "${#_dfx_replay_clean[@]}" -eq 0 ]; then
    REPLAY=()
  else
    REPLAY=("${_dfx_replay_clean[@]}")
  fi
  if [ "${#REPLAY[@]}" -eq 0 ]; then
    echo -e "WRAPPER_RESULT\t2\tnone\t-" >&2
    exit 2
  fi
  # Pass through only pass-through flags from the original --run invocation;
  # the replayed argv carries source/type/date/etc. and --overwrite.
  EXTRA=()
  _dfx_prev=""
  for _dfx_arg in "$@"; do
    case "$_dfx_arg" in
      --dry-run|--csv) EXTRA+=("$_dfx_arg") ;;
    esac
    if [ "$_dfx_prev" = "--root" ]; then EXTRA+=(--root "$_dfx_arg"); fi
    if [ "$_dfx_prev" = "--sleep" ]; then EXTRA+=(--sleep "$_dfx_arg"); fi
    _dfx_prev="$_dfx_arg"
  done
  exec bash "$ORIG_SCRIPT" "${REPLAY[@]}" "${EXTRA[@]}"
fi

dfx::cli::begin fetch_wrapper
dfx::cli::common fetch_wrapper overwrite dry-run csv
dfx::cli::value fetch_wrapper source --into SOURCE --help 'Data source'
dfx::cli::value fetch_wrapper type --into FTYPE --help 'Fetch type'
dfx::cli::value fetch_wrapper date --into DATE --help 'Run date'
dfx::cli::value fetch_wrapper symbol --into SYMBOL --help 'Instrument symbol'
# Enum argument that also lands in the path (filename={board_code}), so it
# must reach --resolve-paths, not just the fetch call.
dfx::cli::value fetch_wrapper board-code --into BOARD --help 'Board code'
dfx::cli::value fetch_wrapper start-date --into START --help 'Range start'
dfx::cli::value fetch_wrapper end-date --into END --help 'Range end'
dfx::cli::value fetch_wrapper sleep --into SLEEP --help 'Seconds between units (overrides rate_limit.interval)'
dfx::cli::finish fetch_wrapper usage -- "$@" || exit $?

if [ -z "$SOURCE" ] || [ -z "$FTYPE" ]; then
  usage; exit 2
fi
# --date + --symbol is legal for `single` types (e.g. stock_index_single:
# cli_args=[date, symbol]); only the date-vs-range combination is exclusive.
if [ -n "$DATE" ] && { [ -n "$START" ] || [ -n "$END" ]; }; then
  dfx::die "--date and --start-date/--end-date are mutually exclusive" && exit 2
fi

dfx::config::load_paths "$ROOT" || true
# D26: operate from the project root so all relative paths share one base.
dfx::cd_root "$ROOT" || true
UNIT_TAG="${SOURCE}/${FTYPE}"
[ -n "$DATE" ] && UNIT_TAG="${UNIT_TAG}@${DATE}"
[ -n "$SYMBOL" ] && UNIT_TAG="${UNIT_TAG}@${SYMBOL}"
[ -n "$BOARD" ] && UNIT_TAG="${UNIT_TAG}@${BOARD}"

# Business logging: leveled + persisted. When the batch owns the run it
# exports DFX_LOG_FILE so every unit appends to the same file (their stderr is
# captured per-unit by the batch, so the file is the durable record).
dfx::log::init --root "$ROOT" --name fetch-wrapper || true

# ---- 1. resolve paths through the python CLI (single source of truth) ----
resolve_args=(--source "$SOURCE" --type "$FTYPE" --resolve-paths --root "$ROOT")
[ -n "$DATE" ]   && resolve_args+=(--date "$DATE")
[ -n "$SYMBOL" ] && resolve_args+=(--symbol "$SYMBOL")
[ -n "$BOARD" ]  && resolve_args+=(--board-code "$BOARD")
[ -n "$START" ]  && resolve_args+=(--start-date "$START")
[ -n "$END" ]    && resolve_args+=(--end-date "$END")

# Resident worker (opt-in): when the batch started one for this source, both
# the resolve and the fetch become requests to that warm process instead of a
# fresh `python -m darwin_fetcher...` per unit. The wrapper keeps the
# checkpoint logic unchanged; a worker that is missing, dies or times out
# silently falls back to the one-shot path below.
WORKER_READY=0
if [ -n "${DFX_WORKER_DIR:-}" ] && [ -n "${DFX_WORKER_NAME:-}" ]; then
  if dfx::dsh::use worker >/dev/null 2>&1 \
      && dsh::worker::alive "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR"; then
    WORKER_READY=1
  fi
fi

# One payload shape for both ops:
#   op|source|type|date|symbol|board|start|end|root|ow|csv|dry|marker|sleep
# Root and marker in real Windows form, computed once per wrapper.
# The payload is one string, so MSYS does NOT translate "/tmp/x" for a child
# process the way it does for argv: python would read it as <current drive>:\tmp.
# A resident worker does not inherit the wrapper's per-unit environment, so
# DFX_SUSPICIOUS_EMPTY_MARKER (fetch op only) and the optional --sleep override
# travel in the payload.
_DFX_WORKER_ROOT=""
worker_root_native() {
  if [ -z "$_DFX_WORKER_ROOT" ]; then
    _DFX_WORKER_ROOT="$(dfx::worker::native_path "$ROOT")"
  fi
  printf '%s' "$_DFX_WORKER_ROOT"
}

worker_payload() {  # <op>
  local native_root="" native_marker=""
  native_root="$(worker_root_native)"
  if [ "$1" = "fetch" ] && [ -n "${DFX_SUSPICIOUS_EMPTY_MARKER:-}" ]; then
    native_marker="$(dfx::worker::native_path "$DFX_SUSPICIOUS_EMPTY_MARKER")"
  fi
  printf '%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s|%s' "$1" "$SOURCE" "$FTYPE" \
    "$DATE" "$SYMBOL" "$BOARD" "$START" "$END" "$native_root" \
    "$OVERWRITE" "$CSV" "$DRY_RUN" "$native_marker" "$SLEEP"
}

resolved=""
if [ "$WORKER_READY" -eq 1 ]; then
  if ! dsh::worker::request "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR" \
      --payload "$(worker_payload resolve)" --timeout "${DFX_WORKER_TIMEOUT:-120}" \
      --into resolved; then
    # A worker that cannot answer must not fail the unit: degrade loudly and
    # let the one-shot path below do the work.
    dfx::log::warn "WORKER ${UNIT_TAG}: resolve request failed, falling back"
    WORKER_READY=0
  fi
fi
if [ "$WORKER_READY" -eq 0 ]; then
  if ! resolved=$($DARWIN_FETCHER_BIN "${resolve_args[@]}" 2>/dev/null); then
    echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG}"
    exit 2
  fi
fi
IFS=$'\t' read -r DATA_REL MANIFEST_REL DATE_KEY FILENAME DATEX RESOLVED_DATE <<< "$resolved"
[ -n "$DATE_KEY" ] || { echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG}"; exit 2; }

# Pin the run day for the fetching process. Types whose path is keyed by
# {datex_c} would otherwise re-derive it from the wall clock, and a run that
# straddles local midnight would write the file under a different directory
# than the one the checkpoint records.
if [ -n "$DATEX" ]; then
  export DFX_DATEX="$DATEX"
fi

# Adopt the resolved trading day -- the default the python tier applied when
# the caller omitted --date -- so the unit tag, the fetch invocation and the
# checkpoint all refer to the same day.
if [ -z "$DATE" ] && [ -n "$RESOLVED_DATE" ]; then
  DATE="$RESOLVED_DATE"
  UNIT_TAG="${SOURCE}/${FTYPE}@${DATE}"
  [ -n "$SYMBOL" ] && UNIT_TAG="${UNIT_TAG}@${SYMBOL}"
  [ -n "$BOARD" ] && UNIT_TAG="${UNIT_TAG}@${BOARD}"
fi

DONE_BASE="$(dfx::done::base_path "$ROOT" "$SOURCE" "$FTYPE" "$DATE_KEY")"
MANIFEST_ABS="$ROOT/$MANIFEST_REL"
CMD_JSON="$(dfx::done::command_json "$ORIG_SCRIPT" "${ORIG_ARGS[@]}")"
CMD_JSON="${CMD_JSON:-[]}"

# ---- 2. per-unit lock (B8) ----
# Taken BEFORE the gate so two concurrent batches cannot both miss the
# checkpoint and both fetch. Busy is not a failure: nothing is recorded and the
# unit is reported as processed, so the other process owns the outcome.
LOCK_NAME="${SOURCE}.${FTYPE}.${DATE_KEY}.${FILENAME}"
LOCK_NAME="${LOCK_NAME//[^A-Za-z0-9_.-]/_}"
# Capture the status with `||`, not `if ! ...`: inside the branch `$?` is the
# status of the negation, which is always 0.
LOCK_RC=0
dfx::lock::acquire_unit "$ROOT" fetch "$LOCK_NAME" || LOCK_RC=$?
if [ "$LOCK_RC" -ne 0 ]; then
  if [ "$LOCK_RC" -eq 8 ]; then
    dfx::log::debug "LOCKED ${UNIT_TAG}: another process owns this unit"
    echo -e "WRAPPER_RESULT\t8\tprocessed\t${UNIT_TAG}"
    exit 8
  fi
  # Locking unavailable (no flock on Git Bash, unwritable lock dir): degrade to
  # the pre-lock behaviour rather than failing the unit.
  dfx::log::warn "LOCK ${UNIT_TAG}: unavailable (rc=$LOCK_RC); continuing unlocked"
fi

# ---- 3. checkpoint gate ----
if [ "$OVERWRITE" -eq 1 ]; then
  if ! dfx::done::clear "$DONE_BASE" "$FILENAME"; then
    dfx::die "${UNIT_TAG}: failed to clear checkpoints under ${DONE_BASE}" && exit 2
  fi
elif dfx::done::is_processed "$DONE_BASE" "$FILENAME" "$MANIFEST_ABS"; then
  dfx::log::debug "SKIP ${UNIT_TAG}: checkpoint exists"
  echo -e "WRAPPER_RESULT\t6\tprocessed\t${UNIT_TAG}"
  exit 6
fi

# A retry (the gate passed while a stale empty./fail. checkpoint survives) must
# really re-download: python raises ExistsError (exit 6) when the target data
# file already exists, which would rewrite the same empty. record forever
# without consuming the attempt budget -- the D22 same-day empty retry would
# never re-query the source at all. Clearing the checkpoint here would reset
# the budget, so instead force the data overwrite and keep the record.
if [ "$OVERWRITE" -eq 0 ] \
    && { [ -e "$DONE_BASE/empty.$FILENAME.json" ] \
         || [ -e "$DONE_BASE/fail.$FILENAME.json" ]; }; then
  OVERWRITE=1
  dfx::log::debug "RETRY ${UNIT_TAG}: stale checkpoint present, forcing data overwrite"
fi

# ---- 4. invoke the python tier ----
fetch_args=(--source "$SOURCE" --type "$FTYPE" --root "$ROOT")
[ -n "$DATE" ]   && fetch_args+=(--date "$DATE")
[ -n "$SYMBOL" ] && fetch_args+=(--symbol "$SYMBOL")
[ -n "$BOARD" ]  && fetch_args+=(--board-code "$BOARD")
[ -n "$START" ]  && fetch_args+=(--start-date "$START")
[ -n "$END" ]    && fetch_args+=(--end-date "$END")
[ "$OVERWRITE" -eq 1 ] && fetch_args+=(--overwrite)
[ "$DRY_RUN" -eq 1 ]   && fetch_args+=(--dry-run)
[ "$CSV" -eq 1 ]       && fetch_args+=(--csv)
[ -n "$SLEEP" ]        && fetch_args+=(--sleep "$SLEEP")

STARTED_AT="$(dfx::now_iso)"
dfx::log::debug "RUN ${UNIT_TAG}"
set +e
if [ "$WORKER_READY" -eq 1 ]; then
  worker_rc=""
  if dsh::worker::request "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR" \
      --payload "$(worker_payload fetch)" --timeout "${DFX_WORKER_TIMEOUT:-900}" \
      --into worker_rc && [ -n "$worker_rc" ]; then
    EXIT_CODE="$worker_rc"               # server owns failure semantics via --fail-codes
  else
    dfx::log::warn "WORKER ${UNIT_TAG}: fetch request failed, falling back"
    WORKER_READY=0
    $DARWIN_FETCHER_BIN "${fetch_args[@]}"
    EXIT_CODE=$?
  fi
else
  $DARWIN_FETCHER_BIN "${fetch_args[@]}"
  EXIT_CODE=$?
fi
set -e
FINISHED_AT="$(dfx::now_iso)"

# ---- 5. write the checkpoint: pure function of (exit code, manifest) ----
# The rules live in lib/done.sh so the batch tier (--fetch-batch) commits
# units with exactly the same code instead of a copy.
set +e
dfx::done::commit_unit "$ROOT" "$SOURCE" "$FTYPE" "$UNIT_TAG" "$DONE_BASE" \
  "$FILENAME" "$MANIFEST_REL" "$MANIFEST_ABS" "$DATA_REL" "$EXIT_CODE" \
  "$STARTED_AT" "$FINISHED_AT" "$CMD_JSON" "$DRY_RUN"
EXIT_CODE=$?
set -e
exit "$EXIT_CODE"
