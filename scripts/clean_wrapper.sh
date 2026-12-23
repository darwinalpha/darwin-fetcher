#!/usr/bin/env bash
#scripts/clean_wrapper.sh
# clean_wrapper.sh - the wrapper tier of the clean stage.
#
# One unit = one fetch done record. Responsibilities mirror fetch_wrapper.sh:
#   1. freshness gate  - skip units whose clean checkpoint is still fresh
#                        (source_data_hash == the fetch record's data_hash;
#                        the authoritative tier under the mtime scan -- see
#                        lib/clean_done.sh) and converge checkpoint mtimes.
#                        Contract/rule changes are NOT detected here: re-clean
#                        them with `clean_batch.sh --all` or --overwrite.
#   2. invoke python   - run `darwin-clean` for exactly this fetch unit
#   3. write checkpoint- a record that is a pure function of
#                        (exit code, CLEAN_RESULT outputs), per clean_done.sh
#
# The python tier never touches data/done. All coordination state lives here.
#
# Usage:
#   clean_wrapper.sh --fetch-done data/done/fetch/{src}/{type}/{dk}/done.{fn}.json \
#                    [--root DIR] [--overwrite] [--dry-run] [--csv]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   clean_wrapper.sh --run data/done/clean/{src}/{type}/{dk}/done.{fn}.json \
#                    [--root DIR] [--dry-run] [--csv]
#
# Exit codes (python protocol passthrough):
#   0 ok | 5 skipped (empty fetch / no mapping) | 6 already fresh |
#   1/2/3/4/7 failures | 130 interrupted
#
# The last stdout line is machine-readable (same marker as fetch so the
# worker/aggregation tiers are stage-agnostic):
#   WRAPPER_RESULT <tab> <exit_code> <tab> <prefix-or-none> <tab> <unit_tag>

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"
# shellcheck source=lib/clean_done.sh
. "$SCRIPT_DIR/lib/clean_done.sh"
# shellcheck source=lib/stage_done.sh
. "$SCRIPT_DIR/lib/stage_done.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"
# shellcheck source=lib/events.sh
. "$SCRIPT_DIR/lib/events.sh"

# Clean CLI invocation. Override with DARWIN_CLEAN_BIN (tests use a stub).
if [ -z "${DARWIN_CLEAN_BIN:-}" ]; then
  if command -v darwin-clean >/dev/null 2>&1; then
    DARWIN_CLEAN_BIN="darwin-clean"
  else
    DARWIN_CLEAN_BIN="$DFX_PYTHON -m darwin_fetcher.share.clean"
  fi
  _DFX_CLEAN_CUSTOM_BIN=0
else
  _DFX_CLEAN_CUSTOM_BIN=1
fi

# Clean-stage event queue (kept separate from the fetch-done queue so a
# clean consumer never leases fetch events or vice versa). Off unless set.
DFX_CLEAN_EVENT_QUEUE_DIR="${DFX_CLEAN_EVENT_QUEUE_DIR:-}"

# Capture the invocation for the done record's cmd snapshot.
ORIG_SCRIPT="${BASH_SOURCE[0]}"
ORIG_ARGS=("$@")

usage() {
  cat >&2 <<'EOF'
usage: clean_wrapper.sh --fetch-done data/done/fetch/{src}/{type}/{dk}/done.{fn}.json
                        [--root DIR] [--overwrite] [--dry-run] [--csv]
       clean_wrapper.sh --run DONE_FILE [--root DIR] [--dry-run] [--csv]
EOF
}

FETCH_DONE=""; ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0; TEST_DIR=""

# --run <done-file>: replay this wrapper's own recorded argv. The record stores
# `--fetch-done <fetch-record>`; we re-exec with it plus --overwrite so the unit
# is really re-cleaned. A fetch done record (no usable cmd for this wrapper)
# falls back to cleaning that fetch record directly.
RUN_RECORD=""
_dfx_run_idx=0
for _dfx_arg in "$@"; do
  if [ "$_dfx_arg" = "--run" ]; then
    _dfx_run_idx=1
    continue
  fi
  if [ "$_dfx_run_idx" -eq 1 ]; then
    if [ -z "$RUN_RECORD" ]; then RUN_RECORD="$_dfx_arg"; fi
    _dfx_run_idx=0
  fi
done
if [ -n "$RUN_RECORD" ]; then
  _dfx_prev=""
  _dfx_run_root=""
  EXTRA=()
  for _dfx_arg in "$@"; do
    case "$_dfx_arg" in
      --dry-run|--csv) EXTRA+=("$_dfx_arg") ;;
      --overwrite) : ;;
    esac
    if [ "$_dfx_prev" = "--root" ]; then
      _dfx_run_root="$_dfx_arg"
      EXTRA+=(--root "$_dfx_arg")
    fi
    _dfx_prev="$_dfx_arg"
  done
  mapfile -t REPLAY < <(dfx::done::replay_args "$RUN_RECORD" "$_dfx_run_root" clean_wrapper.sh)
  if [ "${#REPLAY[@]}" -eq 0 ]; then
    # A fetch done record has no clean_wrapper cmd (or an old/foreign record).
    # In that case --run means "clean this fetch record", but only if the file
    # actually looks like a fetch done record; a foreign wrapper's record is
    # rejected rather than silently mis-replayed.
    _dfx_stage="$("$(dfx::done::jq_bin)" -r '.stage // ""' "$RUN_RECORD" 2>/dev/null || true)"
    if [ "$_dfx_stage" = "fetch" ]; then
      REPLAY=(--fetch-done "$RUN_RECORD")
      [ -n "$_dfx_run_root" ] && REPLAY+=(--root "$_dfx_run_root")
      REPLAY+=(--overwrite)
    fi
  fi
  if [ "${#REPLAY[@]}" -eq 0 ]; then
    echo -e "WRAPPER_RESULT\t2\tnone\t-" >&2
    exit 2
  fi
  exec bash "$ORIG_SCRIPT" "${REPLAY[@]}" "${EXTRA[@]}"
fi

dfx::cli::begin clean_wrapper
dfx::cli::value clean_wrapper fetch-done --into FETCH_DONE --help 'Fetch done record'
dfx::cli::value clean_wrapper root --into ROOT --help 'Project root'
dfx::cli::value clean_wrapper test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  clean_wrapper overwrite --into OVERWRITE_FLAG --help 'Force re-clean'
dfx::cli::flag  clean_wrapper dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  clean_wrapper csv --into CSV_FLAG --help 'Write CSV alongside parquet'
dfx::cli::finish clean_wrapper usage OVERWRITE_FLAG DRY_RUN_FLAG CSV_FLAG -- "$@" || exit $?

[ -n "$FETCH_DONE" ] || { usage; exit 2; }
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
# batch/consumer owns the run, so all units land in one file).
dfx::log::init --root "$ROOT" --name clean-wrapper || true

# Resolve the fetch done path: absolute as-is (POSIX "/" or Windows drive
# "C:/"); otherwise try cwd first (direct invocation), then --root-relative
# (batch/consumer convention). Also try the POSIX form of --root because a
# Windows-native ROOT (C:/...) and a Git Bash cwd (/c/...) spell the same
# directory differently.
case "$FETCH_DONE" in
  /*|[A-Za-z]:[\\/]*) FETCH_DONE_ABS="$FETCH_DONE" ;;
  *)
    if [ -f "$FETCH_DONE" ]; then
      FETCH_DONE_ABS="$(cd "$(dirname "$FETCH_DONE")" && pwd)/$(basename "$FETCH_DONE")"
    elif [ -f "$ROOT/$FETCH_DONE" ]; then
      FETCH_DONE_ABS="$ROOT/$FETCH_DONE"
    elif [ -n "${DFX_PROJECT_DIR:-}" ] && [ -f "$DFX_PROJECT_DIR/$FETCH_DONE" ]; then
      FETCH_DONE_ABS="$DFX_PROJECT_DIR/$FETCH_DONE"
    else
      _posix_root="$(dfx::path::posix "$ROOT")"
      if [ -f "$_posix_root/$FETCH_DONE" ]; then
        FETCH_DONE_ABS="$_posix_root/$FETCH_DONE"
      else
        FETCH_DONE_ABS="$ROOT/$FETCH_DONE"
      fi
    fi
    ;;
esac
if [ ! -f "$FETCH_DONE_ABS" ]; then
  echo -e "WRAPPER_RESULT\t2\tnone\t-"
  exit 2
fi
# The cwd branch above yields a Git Bash POSIX path while ROOT is native on
# Windows. Normalize before projecting the relative path, otherwise Python
# resolves "/d/..." as "D:\d\..." and cannot find the fetch record.
FETCH_DONE_ABS="$(dfx::path::native "$FETCH_DONE_ABS")"

# ---- project the fetch record into clean-unit coordinates ----
SOURCE="$(dfx::done::record_field "$FETCH_DONE_ABS" source)"
FTYPE="$(dfx::done::record_field "$FETCH_DONE_ABS" type)"
UNIT_TAG="$(dfx::done::record_field "$FETCH_DONE_ABS" unit)"
MANIFEST_REL="$(dfx::done::record_field "$FETCH_DONE_ABS" manifest_path)"
# Legacy records (pre-D23) store the manifest under "manifest"; mirror the
# clean_cli fallback so old checkpoints still parse.
[ -z "$MANIFEST_REL" ] && MANIFEST_REL="$(dfx::done::record_field "$FETCH_DONE_ABS" manifest)"
FETCH_HASH="$(dfx::done::record_field "$FETCH_DONE_ABS" data_hash)"
if [ -z "$SOURCE" ] || [ -z "$FTYPE" ] || [ -z "$MANIFEST_REL" ]; then
  echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG:--}"
  exit 2
fi
DATE_KEY="$(basename "$(dirname "$MANIFEST_REL")")"
MANIFEST_BASE="$(basename "$MANIFEST_REL")"
FILENAME="${MANIFEST_BASE%.parquet.meta.json}"
UNIT_TAG="${UNIT_TAG:-${SOURCE}/${FTYPE}@${FILENAME}}"

FETCH_DONE_REL="$(dfx::path::relative "$ROOT" "$FETCH_DONE_ABS")"

CLEAN_BASE="$(dfx::clean::base_path "$ROOT" "$SOURCE" "$FTYPE" "$DATE_KEY")"

# Mapped clean types are decided by the python tier at run time; the wrapper
# deliberately does NOT resolve them (one python startup per unit -- pandas
# import -- dominated the sweep) and does NOT compute a rule fingerprint:
# freshness is hash-only, and contract/rule changes are re-driven by
# `clean_batch.sh --all` / --overwrite (user's manual policy).

# ---- 1. freshness gate ----
if [ "$OVERWRITE" -eq 1 ]; then
  dfx::clean::clear "$CLEAN_BASE" "$FILENAME"
elif dfx::clean::is_fresh "$CLEAN_BASE" "$FILENAME" "$FETCH_DONE_ABS"; then
  # Converge mtimes so the batch mtime scan stops re-selecting this unit
  # after an idempotent fetch re-write (content identical, mtime newer).
  for p in "$CLEAN_BASE/done.$FILENAME.json" "$CLEAN_BASE/empty.$FILENAME.json" \
           "$CLEAN_BASE/skip.$FILENAME.json"; do
    [ -e "$p" ] && touch "$p" 2>/dev/null || true
  done
  dfx::log "SKIP ${UNIT_TAG}: clean checkpoint fresh"
  echo -e "WRAPPER_RESULT\t6\tprocessed\t${UNIT_TAG}"
  exit 6
fi

# ---- 2. invoke the python tier ----
# The wrapper owns the decision to clean; stale re-runs must replace the
# previous outputs, so --overwrite is always passed past the gate.
clean_args=(--fetch-done "$FETCH_DONE_REL" --root "$ROOT" --overwrite)
[ "$CSV" -eq 1 ]     && clean_args+=(--csv)
[ "$DRY_RUN" -eq 1 ] && clean_args+=(--check)

STARTED_AT="$(dfx::now_iso)"
dfx::log "RUN clean ${UNIT_TAG}"
set +e
if [ "$_DFX_CLEAN_CUSTOM_BIN" -eq 0 ] && [ -n "${DFX_WORKER_DIR:-}" ] && [ -n "${DFX_WORKER_NAME:-}" ]; then
  native_root="$(dfx::worker::native_path "$ROOT")"
  payload="clean|${FETCH_DONE_REL}|${native_root}|1|${CSV}|${DRY_RUN}|"
  if dfx::worker::stage_request "$payload" "${DFX_WORKER_TIMEOUT:-900}" EXIT_CODE CLEAN_OUT; then
    :
  else
    dfx::log::warn "WORKER ${UNIT_TAG}: clean request failed, falling back"
    CLEAN_OUT="$($DARWIN_CLEAN_BIN "${clean_args[@]}" 2>/dev/null)"
    EXIT_CODE=$?
  fi
else
  CLEAN_OUT="$($DARWIN_CLEAN_BIN "${clean_args[@]}" 2>/dev/null)"
  EXIT_CODE=$?
fi
set -e
FINISHED_AT="$(dfx::now_iso)"

# ---- 3. checkpoint: pure function of (exit code, CLEAN_RESULT) ----
# grep finds nothing on fail/interrupt paths; `|| true` keeps the pipeline
# alive under set -e/pipefail (RESULT_LINE simply stays empty).
RESULT_LINE="$(printf '%s\n' "$CLEAN_OUT" | grep -a '^CLEAN_RESULT' | tail -1 || true)"
RC_OUT=""; UNIT_OUT=""; OUTPUTS_JSON="-"
if [ -n "$RESULT_LINE" ]; then
  IFS=$'\t' read -r _ RC_OUT UNIT_OUT OUTPUTS_JSON <<< "$RESULT_LINE"
fi

PREFIX=""
REBUILT=0
case "$EXIT_CODE" in
  0)
    if [ "$RC_OUT" != "0" ]; then
      # Exit 0 without a parsable CLEAN_RESULT line: broken contract.
      dfx::log::error "${UNIT_TAG}: exit 0 without a CLEAN_RESULT line"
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
  RECORD_PATH="$(dfx::clean::write "$CLEAN_BASE" "$FILENAME" "$PREFIX" "$UNIT_TAG" \
    "$SOURCE" "$FTYPE" "$FETCH_DONE_REL" "$MANIFEST_REL" "$FETCH_HASH" \
    "$EXIT_CODE" "$STARTED_AT" "$FINISHED_AT" \
    "$OUTPUTS_JSON" "$CMD_JSON" "$REBUILT")"
  dfx::log "CLEAN-DONE ${UNIT_TAG}: ${PREFIX}"

  # D25 symmetry: fire-and-forget on done. only, into the clean queue.
  if [ "$PREFIX" = "done." ] && [ -n "$RECORD_PATH" ] && [ -n "$DFX_CLEAN_EVENT_QUEUE_DIR" ]; then
    (
      export DFX_EVENT_QUEUE_DIR="$DFX_CLEAN_EVENT_QUEUE_DIR"
      dfx::event::emit_done "$UNIT_TAG" "clean" "$RECORD_PATH" \
        "$ROOT/$MANIFEST_REL" "$FINISHED_AT"
    )
  fi
fi

echo -e "WRAPPER_RESULT\t${EXIT_CODE}\t${PREFIX:-none}\t${UNIT_TAG}"
exit "$EXIT_CODE"
