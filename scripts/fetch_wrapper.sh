#!/usr/bin/env bash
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
#
# The last stdout line is a machine-readable summary:
#   WRAPPER_RESULT <tab> <exit_code> <tab> <prefix-or-none> <tab> <unit_tag>

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"

usage() {
  cat >&2 <<'EOF'
usage: fetch_wrapper.sh --source SRC --type TYPE [--date DATE |
         --symbol SY --start-date D1 --end-date D2]
         [--root DIR] [--overwrite] [--dry-run] [--csv]
EOF
}

SOURCE=""; FTYPE=""; DATE=""; SYMBOL=""; START=""; END=""
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2 ;;
    --type) FTYPE="$2"; shift 2 ;;
    --date) DATE="$2"; shift 2 ;;
    --symbol) SYMBOL="$2"; shift 2 ;;
    --start-date) START="$2"; shift 2 ;;
    --end-date) END="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --overwrite) OVERWRITE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

if [ -z "$SOURCE" ] || [ -z "$FTYPE" ]; then
  usage; exit 2
fi
if [ -n "$DATE" ] && { [ -n "$SYMBOL" ] || [ -n "$START" ] || [ -n "$END" ]; }; then
  dfx::die "--date and --symbol/--start-date/--end-date are mutually exclusive" && exit 2
fi

ROOT="$(cd "${ROOT:-.}" && pwd)"
UNIT_TAG="${SOURCE}/${FTYPE}"
[ -n "$DATE" ] && UNIT_TAG="${UNIT_TAG}@${DATE}"
[ -n "$SYMBOL" ] && UNIT_TAG="${UNIT_TAG}@${SYMBOL}"

# ---- 1. resolve paths through the python CLI (single source of truth) ----
resolve_args=(--source "$SOURCE" --type "$FTYPE" --resolve-paths --root "$ROOT")
[ -n "$DATE" ]   && resolve_args+=(--date "$DATE")
[ -n "$SYMBOL" ] && resolve_args+=(--symbol "$SYMBOL")
[ -n "$START" ]  && resolve_args+=(--start-date "$START")
[ -n "$END" ]    && resolve_args+=(--end-date "$END")

if ! resolved=$($DARWIN_FETCHER_BIN "${resolve_args[@]}" 2>/dev/null); then
  echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG}"
  exit 2
fi
IFS=$'\t' read -r DATA_REL MANIFEST_REL DATE_KEY FILENAME <<< "$resolved"
[ -n "$DATE_KEY" ] || { echo -e "WRAPPER_RESULT\t2\tnone\t${UNIT_TAG}"; exit 2; }

DONE_BASE="$(dfx::done::base_path "$ROOT" "$SOURCE" "$FTYPE" "$DATE_KEY")"
MANIFEST_ABS="$ROOT/$MANIFEST_REL"

# ---- 2. checkpoint gate ----
if [ "$OVERWRITE" -eq 1 ]; then
  dfx::done::clear "$DONE_BASE" "$FILENAME"
elif dfx::done::is_processed "$DONE_BASE" "$FILENAME"; then
  dfx::log "SKIP ${UNIT_TAG}: checkpoint exists"
  echo -e "WRAPPER_RESULT\t6\tprocessed\t${UNIT_TAG}"
  exit 6
fi

# ---- 3. invoke the python tier ----
fetch_args=(--source "$SOURCE" --type "$FTYPE" --root "$ROOT")
[ -n "$DATE" ]   && fetch_args+=(--date "$DATE")
[ -n "$SYMBOL" ] && fetch_args+=(--symbol "$SYMBOL")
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

# ---- 4. write the checkpoint: pure function of (exit code, manifest) ----
PREFIX=""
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
      EXIT_CODE=0
    else
      dfx::log "WARN ${UNIT_TAG}: exit 6 without a success manifest"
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
  dfx::done::write "$DONE_BASE" "$FILENAME" "$PREFIX" "fetch" "$SOURCE" "$FTYPE" \
    "$MANIFEST_REL" "$MANIFEST_ABS" "$EXIT_CODE" "$STARTED_AT" "$FINISHED_AT" >/dev/null
  dfx::log "DONE ${UNIT_TAG}: ${PREFIX}"
fi

echo -e "WRAPPER_RESULT\t${EXIT_CODE}\t${PREFIX:-none}\t${UNIT_TAG}"
exit "$EXIT_CODE"
