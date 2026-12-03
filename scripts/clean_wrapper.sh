#!/usr/bin/env bash
#scripts/clean_wrapper.sh
# clean_wrapper.sh - the wrapper tier of the clean stage.
#
# One unit = one fetch done record. Responsibilities mirror fetch_wrapper.sh:
#   1. freshness gate  - skip units whose clean checkpoint is still fresh
#                        (source_data_hash + contract fingerprint both agree;
#                        the authoritative tier under the mtime scan — see
#                        lib/clean_done.sh) and converge checkpoint mtimes
#   2. invoke python   - run `darwin-clean` for exactly this fetch unit
#   3. write checkpoint- a record that is a pure function of
#                        (exit code, CLEAN_RESULT outputs), per clean_done.sh
#
# The python tier never touches data/done. All coordination state lives here.
#
# Usage:
#   clean_wrapper.sh --fetch-done data/done/fetch/{src}/{type}/{dk}/done.{fn}.json \
#                    [--root DIR] [--overwrite] [--dry-run] [--csv]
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
EOF
}

FETCH_DONE=""; ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0

while [ $# -gt 0 ]; do
  case "$1" in
    --fetch-done) FETCH_DONE="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --overwrite) OVERWRITE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

[ -n "$FETCH_DONE" ] || { usage; exit 2; }
ROOT="$(cd "${ROOT:-.}" && pwd)"

# Business logging: leveled + persisted (DFX_LOG_FILE is inherited when the
# batch/consumer owns the run, so all units land in one file).
dfx::log::init --root "$ROOT" --name clean-wrapper || true

# Resolve the fetch done path: absolute as-is (POSIX "/" or Windows drive
# "C:/"); otherwise try cwd first (direct invocation), then --root-relative
# (batch/consumer convention).
case "$FETCH_DONE" in
  /*|[A-Za-z]:[\\/]*) FETCH_DONE_ABS="$FETCH_DONE" ;;
  *)
    if [ -f "$FETCH_DONE" ]; then
      FETCH_DONE_ABS="$(cd "$(dirname "$FETCH_DONE")" && pwd)/$(basename "$FETCH_DONE")"
    else
      FETCH_DONE_ABS="$ROOT/$FETCH_DONE"
    fi
    ;;
esac
if [ ! -f "$FETCH_DONE_ABS" ]; then
  echo -e "WRAPPER_RESULT\t2\tnone\t-"
  exit 2
fi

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

case "$FETCH_DONE_ABS" in
  "$ROOT"/*) FETCH_DONE_REL="${FETCH_DONE_ABS#"$ROOT"/}" ;;
  *) FETCH_DONE_REL="$FETCH_DONE_ABS" ;;
esac

CLEAN_BASE="$(dfx::clean::base_path "$ROOT" "$SOURCE" "$FTYPE" "$DATE_KEY")"

# ---- mapped clean types + current rule fingerprint (one python call) ----
MAPPING_INFO="$(dfx::py - "$SOURCE" "$FTYPE" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_fetcher import cleaner, config

config.load_config()
source, fetch_type = sys.argv[1], sys.argv[2]
mapped = config.clean_map_for(source, fetch_type)
fingerprint = cleaner.fingerprint_for(source, fetch_type, mapped) if mapped else ""
print(",".join(mapped))
print(fingerprint)
PYEOF
)"
MAPPING_RC=$?
CLEAN_TYPES="$(printf '%s\n' "$MAPPING_INFO" | sed -n '1p')"
FINGERPRINT="$(printf '%s\n' "$MAPPING_INFO" | sed -n '2p')"

# A failed python tier is NOT "no mapping": writing a terminal skip. checkpoint
# here would hide a transient error (e.g. DARWIN_FETCHER_PYTHON unset) forever.
if [ "$MAPPING_RC" -ne 0 ]; then
  dfx::log::error "${UNIT_TAG}: cannot resolve clean mapping (python tier error)"
  echo -e "WRAPPER_RESULT\t1\tnone\t${UNIT_TAG}"
  exit 1
fi

if [ -z "$CLEAN_TYPES" ]; then
  if [ "$DRY_RUN" -eq 0 ]; then
    NOW="$(dfx::now_iso)"
    dfx::clean::write "$CLEAN_BASE" "$FILENAME" "skip." "$UNIT_TAG" "$SOURCE" "$FTYPE" \
      "$FETCH_DONE_REL" "$MANIFEST_REL" "$FETCH_HASH" "-" \
      "5" "$NOW" "$NOW" "[]" "[]"
  fi
  dfx::log "SKIP ${UNIT_TAG}: no clean mapping for ${SOURCE}/${FTYPE}"
  echo -e "WRAPPER_RESULT\t5\tskip.\t${UNIT_TAG}"
  exit 5
fi

# ---- 1. freshness gate ----
if [ "$OVERWRITE" -eq 1 ]; then
  dfx::clean::clear "$CLEAN_BASE" "$FILENAME"
elif dfx::clean::is_fresh "$CLEAN_BASE" "$FILENAME" "$FETCH_DONE_ABS" "$FINGERPRINT"; then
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
CLEAN_OUT="$($DARWIN_CLEAN_BIN "${clean_args[@]}" 2>/dev/null)"
EXIT_CODE=$?
set -e
FINISHED_AT="$(dfx::now_iso)"

# ---- 3. checkpoint: pure function of (exit code, CLEAN_RESULT) ----
# grep finds nothing on fail/interrupt paths; `|| true` keeps the pipeline
# alive under set -e/pipefail (RESULT_LINE simply stays empty).
RESULT_LINE="$(printf '%s\n' "$CLEAN_OUT" | grep -a '^CLEAN_RESULT' | tail -1 || true)"
RC_OUT=""; UNIT_OUT=""; FINGERPRINT_OUT=""; OUTPUTS_JSON="-"
if [ -n "$RESULT_LINE" ]; then
  IFS=$'\t' read -r _ RC_OUT UNIT_OUT FINGERPRINT_OUT OUTPUTS_JSON <<< "$RESULT_LINE"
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
      ROWS="$(dfx::py - "$OUTPUTS_JSON" <<'PYEOF'
import json, sys

try:
    outputs = json.loads(sys.argv[1])
except (OSError, ValueError):
    outputs = []
print(sum(int(o.get("rows", 0)) for o in outputs if isinstance(o, dict)))
PYEOF
)"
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
    "$FINGERPRINT_OUT" "$EXIT_CODE" "$STARTED_AT" "$FINISHED_AT" \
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
