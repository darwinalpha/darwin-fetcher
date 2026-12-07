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
#                    [--root DIR] [--overwrite] [--dry-run] [--csv]
#   fetch_wrapper.sh --source tushare --type stock_hist --symbol 600000.SH \
#                    --start-date 2026-01-01 --end-date 2026-01-31 [--root DIR]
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
         [--root DIR] [--overwrite] [--dry-run] [--csv]
EOF
}

SOURCE=""; FTYPE=""; DATE=""; SYMBOL=""; START=""; END=""; BOARD=""
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0; PLAN=""; PLAN_ITEM=""

dfx::cli::begin fetch_wrapper
dfx::cli::value fetch_wrapper source --into SOURCE --help 'Data source'
dfx::cli::value fetch_wrapper type --into FTYPE --help 'Fetch type'
dfx::cli::value fetch_wrapper date --into DATE --help 'Run date'
dfx::cli::value fetch_wrapper symbol --into SYMBOL --help 'Instrument symbol'
# Enum argument that also lands in the path (filename={board_code}), so it
# must reach --resolve-paths, not just the fetch call.
dfx::cli::value fetch_wrapper board-code --into BOARD --help 'Board code'
dfx::cli::value fetch_wrapper start-date --into START --help 'Range start'
dfx::cli::value fetch_wrapper end-date --into END --help 'Range end'
dfx::cli::value fetch_wrapper root --into ROOT --help 'Project root'
# B1: the batch resolved this (type, date)'s paths once and wrote a plan file;
# --plan-item selects this unit's row so the python tier is not started here.
dfx::cli::value fetch_wrapper plan --into PLAN --help 'Batch path plan (TSV)'
dfx::cli::value fetch_wrapper plan-item --into PLAN_ITEM --help 'Row key inside --plan'
dfx::cli::flag  fetch_wrapper overwrite --into OVERWRITE_FLAG --help 'Force refetch'
dfx::cli::flag  fetch_wrapper dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  fetch_wrapper csv --into CSV_FLAG --help 'Write CSV alongside parquet'
dfx::cli::finish fetch_wrapper usage OVERWRITE_FLAG DRY_RUN_FLAG CSV_FLAG -- "$@" || exit $?

if [ -z "$SOURCE" ] || [ -z "$FTYPE" ]; then
  usage; exit 2
fi
# --date + --symbol is legal for `single` types (e.g. stock_index_single:
# cli_args=[date, symbol]); only the date-vs-range combination is exclusive.
if [ -n "$DATE" ] && { [ -n "$START" ] || [ -n "$END" ]; }; then
  dfx::die "--date and --start-date/--end-date are mutually exclusive" && exit 2
fi

ROOT="$(cd "${ROOT:-.}" && pwd)"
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

# B1: reuse the batch's resolve. --resolve-paths costs ~0.5s (interpreter +
# config) per unit; the batch already ran it once for the whole item list, so a
# loop run reads its own row instead of starting python again. Any mismatch
# (no plan, missing row) falls back to resolving here.
PLAN_ROW=""
if [ -n "$PLAN" ] && [ -f "$PLAN" ] && [ -n "$PLAN_ITEM" ]; then
  PLAN_ROW="$(awk -F'\t' -v k="$PLAN_ITEM" '$1 == k { print; exit }' "$PLAN" 2>/dev/null)"
fi
if [ -n "$PLAN_ROW" ]; then
  IFS=$'\t' read -r _plan_item DATA_REL MANIFEST_REL DATE_KEY FILENAME DATEX RESOLVED_DATE <<< "$PLAN_ROW"
else
  if ! resolved=$($DARWIN_FETCHER_BIN "${resolve_args[@]}" 2>/dev/null); then
    echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG}"
    exit 2
  fi
  IFS=$'\t' read -r DATA_REL MANIFEST_REL DATE_KEY FILENAME DATEX RESOLVED_DATE <<< "$resolved"
fi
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
    dfx::log "LOCKED ${UNIT_TAG}: another process owns this unit"
    echo -e "WRAPPER_RESULT\t8\tprocessed\t${UNIT_TAG}"
    exit 8
  fi
  # Locking unavailable (no flock on Git Bash, unwritable lock dir): degrade to
  # the pre-lock behaviour rather than failing the unit.
  dfx::log::warn "LOCK ${UNIT_TAG}: unavailable (rc=$LOCK_RC); continuing unlocked"
fi

# ---- 3. checkpoint gate ----
if [ "$OVERWRITE" -eq 1 ]; then
  dfx::done::clear "$DONE_BASE" "$FILENAME"
elif dfx::done::is_processed "$DONE_BASE" "$FILENAME" "$MANIFEST_ABS"; then
  dfx::log "SKIP ${UNIT_TAG}: checkpoint exists"
  echo -e "WRAPPER_RESULT\t6\tprocessed\t${UNIT_TAG}"
  exit 6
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

STARTED_AT="$(dfx::now_iso)"
dfx::log "RUN ${UNIT_TAG}"
set +e
$DARWIN_FETCHER_BIN "${fetch_args[@]}"
EXIT_CODE=$?
set -e
FINISHED_AT="$(dfx::now_iso)"

# ---- 5. write the checkpoint: pure function of (exit code, manifest) ----
PREFIX=""
REBUILT=0
case "$EXIT_CODE" in
  0)
    ROWS="$(dfx::done::manifest_field "$MANIFEST_ABS" rows)"
    PREFIX="$(dfx::done::prefix_for_exit 0 "$ROWS")"
    ;;
  6)
    # Parquet existed from an earlier run: idempotent backfill. Only mark
    # done. when the manifest proves a successful write.
    STATUS="$(dfx::done::manifest_field "$MANIFEST_ABS" status)"
    if [ "$STATUS" = "success" ] || [ "$STATUS" = "empty" ]; then
      ROWS="$(dfx::done::manifest_field "$MANIFEST_ABS" rows)"
      PREFIX="$(dfx::done::prefix_for_exit 0 "$ROWS")"
      dfx::log "BACKFILL ${UNIT_TAG}: manifest verified, writing ${PREFIX}"
      # The original batch invocation is unknowable from raw/manifest; mark
      # this as a rebuild instead of attributing a stale cmd to the unit.
      REBUILT=1
      CMD_JSON="[]"
      EXIT_CODE=0
    else
      dfx::log::warn "${UNIT_TAG}: exit 6 without a success manifest"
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
  RECORD_PATH="$(dfx::done::write "$DONE_BASE" "$FILENAME" "$PREFIX" "fetch" \
    "$SOURCE" "$FTYPE" "$MANIFEST_REL" "$MANIFEST_ABS" "$EXIT_CODE" \
    "$STARTED_AT" "$FINISHED_AT" "$CMD_JSON" "$DATA_REL" "$REBUILT")"
  dfx::log "DONE ${UNIT_TAG}: ${PREFIX}"

  # D25: fire-and-forget only on done. (normal 0 or exit-6 backfill).
  # empty./fail./skip. and 130 never reach here; disabled queue is a no-op.
  if [ "$PREFIX" = "done." ] && [ -n "$RECORD_PATH" ]; then
    if [ "$REBUILT" -eq 1 ]; then
      dfx::event::emit_done "$UNIT_TAG" "backfill" "$RECORD_PATH" \
        "$MANIFEST_ABS" "$FINISHED_AT"
    else
      dfx::event::emit_done "$UNIT_TAG" "fetch" "$RECORD_PATH" \
        "$MANIFEST_ABS" "$FINISHED_AT"
    fi
  fi
fi

echo -e "WRAPPER_RESULT\t${EXIT_CODE}\t${PREFIX:-none}\t${UNIT_TAG}"
exit "$EXIT_CODE"
