#!/usr/bin/env bash
# fetch_batch.sh - the orchestration tier of the darwin-fetcher pipeline.
#
# Loops units for one or more types over a trading-date range (cross-section
# types) or a symbol list (loop/hist types), runs fetch_wrapper.sh in
# parallel, and prints a summary. Checkpoint logic lives entirely in the
# wrapper tier; this script only fans out, throttles and aggregates.
#
# Usage:
#   # Cross-section types: one unit per trading day in [start, end]
#   fetch_batch.sh --source ftshare --types stock_snapshot \
#       --start 2026-11-25 --end 2026-11-27 --jobs 4 [--root DIR]
#
#   # Loop/hist types: one unit per symbol over the whole range at once
#   fetch_batch.sh --source tushare --types stock_hist \
#       --start 2026-01-01 --end 2026-01-31 --symbols auto
#
#   # Single day (snapshot twice-a-day schedule, D16)
#   fetch_batch.sh --source ftshare --types stock_snapshot \
#       --start "$(date +%F)" --end "$(date +%F)"
#
# Symbols for loop types:
#   --symbols auto        from darwin-symbols (region derived from type name)
#   --symbols-file FILE   one symbol per line
#   --symbols "A,B,C"     comma-separated
#
# Options: --calendar SSE (exchange_calendar name for date expansion),
#          --jobs N (default 4), --root DIR, --overwrite, --dry-run, --csv
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed.
# Non-trading days in the range simply produce no units.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"

SOURCE=""; TYPES=""; START=""; END=""; SYMBOLS_SPEC=""
CALENDAR="${DARWIN_FETCHER_CALENDAR:-SSE}"; JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0

usage() {
  grep '^#' "$0" | sed 's/^# \{0,1\}//' >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2 ;;
    --types) TYPES="$2"; shift 2 ;;
    --start) START="$2"; shift 2 ;;
    --end) END="$2"; shift 2 ;;
    --symbols) SYMBOLS_SPEC="$2"; shift 2 ;;
    --calendar) CALENDAR="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --overwrite) OVERWRITE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

[ -n "$SOURCE" ] && [ -n "$TYPES" ] && [ -n "$START" ] && [ -n "$END" ] || { usage; exit 2; }
ROOT="$(cd "${ROOT:-.}" && pwd)"
WRAPPER="$SCRIPT_DIR/fetch_wrapper.sh"

# ---- type metadata: category + loop name (via config, not duplication) ----
type_meta() {  # <source> <type> -> "category<TAB>loop"
  dfx::py - "$SOURCE" "$1" <<'PYEOF'
import sys
from darwin_fetcher import config_loader
config_loader.load_config()
source, ftype = sys.argv[1], sys.argv[2]
cfg = config_loader.type_config(source, ftype) or {}
print(f"{cfg.get('category', '')}\t{cfg.get('loop', '')}\t{cfg.get('enabled', True)}")
PYEOF
}

# ---- trading days in range (darwn-calendar; non-trading days -> no units) ----
trading_days() {  # <start> <end> -> compact dates, ascending
  dfx::py - "$1" "$2" "$CALENDAR" <<'PYEOF'
import sys
from darwin_calendar import trading_days_in_range
days = trading_days_in_range(sys.argv[1], sys.argv[2], sys.argv[3])
print("\n".join(sorted(days)))
PYEOF
}

# ---- symbol lists for loop types (darwin-symbols) ----
region_for_type() {  # <type> -> cn|hk|us
  case "$1" in
    stock_us_*|etf_us_*) printf 'us' ;;
    stock_hk_*|etf_hk_*) printf 'hk' ;;
    *) printf 'cn' ;;
  esac
}

symbol_type_for_loop() {  # <loop name> -> darwin-symbols type
  case "$1" in
    *etf*) printf 'etf' ;;
    *index*) printf 'index' ;;   # D21: index codes come from darwin-symbols
    *) printf 'stock' ;;
  esac
}

load_symbols() {  # <type> <loop_name>
  if [ "$SYMBOLS_SPEC" = "auto" ]; then
    local region stype
    region="$(region_for_type "$1")"
    stype="$(symbol_type_for_loop "$2")"
    dfx::py - "$region" "$stype" <<'PYEOF'
import contextlib
import io
import sys

from darwin_symbols import get_symbols

region, stype = sys.argv[1], sys.argv[2]
# The underlying clients announce themselves on stdout on a cold cache; that
# noise must never reach the symbol list the batch loop consumes.
sink = io.StringIO()
with contextlib.redirect_stdout(sink):
    rows = get_symbols(region=region, type=stype)
for symbol in rows["symbol"]:
    print(symbol)
PYEOF
  elif [ -f "$SYMBOLS_SPEC" ]; then
    grep -v '^\s*$' "$SYMBOLS_SPEC" | grep -v '^\s*#'
  elif [ -n "$SYMBOLS_SPEC" ]; then
    printf '%s\n' "$SYMBOLS_SPEC" | tr ',' '\n'
  else
    dfx::log "loop type requires --symbols auto|FILE|LIST"
    return 1
  fi
}

# ---- build the unit list: "type<TAB>extra-args..." ----
UNITS_FILE="$(mktemp)"
trap 'rm -f "$UNITS_FILE"' EXIT

IFS=$',' read -ra TYPE_LIST <<< "$TYPES"
for ftype in "${TYPE_LIST[@]}"; do
  meta="$(type_meta "$ftype")" || exit 2
  CATEGORY="${meta%%$'\t'*}"
  LOOP="$(printf '%s' "$meta" | cut -f2)"
  ENABLED="$(printf '%s' "$meta" | cut -f3)"
  if [ "$ENABLED" != "True" ] && [ "$ENABLED" != "true" ]; then
    dfx::log "SKIP-TYPE $ftype: disabled"
    continue
  fi
  if [ -n "$LOOP" ]; then
    # One unit per symbol; the whole range goes into one call.
    while IFS= read -r sym; do
      [ -n "$sym" ] || continue
      printf '%s\t--symbol %s --start-date %s --end-date %s\n' \
        "$ftype" "$sym" "$START" "$END" >> "$UNITS_FILE"
    done < <(load_symbols "$ftype" "$LOOP")
  else
    # Cross-section: one unit per trading day.
    while IFS= read -r day; do
      [ -n "$day" ] || continue
      printf '%s\t--date %s-%s-%s\n' "$ftype" \
        "${day:0:4}" "${day:4:2}" "${day:6:2}" >> "$UNITS_FILE"
    done < <(trading_days "$START" "$END")
  fi
done

TOTAL="$(grep -c . "$UNITS_FILE" 2>/dev/null || true)"
TOTAL="${TOTAL:-0}"
dfx::log "BATCH $SOURCE [$TYPES] $START..$END: $TOTAL units, jobs=$JOBS"
[ "$TOTAL" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# ---- run wrappers in parallel, collect results ----
RESULTS_DIR="$(mktemp -d)"
trap 'rm -f "$UNITS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

run_unit() {  # <idx> <type> <extra args...>
  local idx="$1" ftype="$2"; shift 2
  local out="$RESULTS_DIR/$idx.out"
  local extra=()
  [ "$OVERWRITE" -eq 1 ] && extra+=(--overwrite)
  [ "$CSV" -eq 1 ] && extra+=(--csv)
  [ "$DRY_RUN" -eq 1 ] && extra+=(--dry-run)
  bash "$WRAPPER" --source "$SOURCE" --type "$ftype" --root "$ROOT" \
    "${extra[@]}" "$@" > "$out" 2>&1
}

IDX=0
while IFS=$'\t' read -r ftype extra; do
  [ -n "$ftype" ] || continue
  # throttle
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do
    sleep 0.2
  done
  IDX=$((IDX + 1))
  # shellcheck disable=SC2086  # extra args are intentionally word-split
  run_unit "$IDX" "$ftype" $extra &
done < "$UNITS_FILE"

FAILS=0; DONE=0; EMPTY=0; SKIP=0; OTHER=0
declare -a FAILED_UNITS=()
wait  # all background wrappers
for out in "$RESULTS_DIR"/*.out; do
  [ -e "$out" ] || continue  # no results at all (e.g. everything skipped)
  line="$(grep -a '^WRAPPER_RESULT' "$out" | tail -1)"
  code="$(printf '%s' "$line" | cut -f2)"
  prefix="$(printf '%s' "$line" | cut -f3)"
  unit="$(printf '%s' "$line" | cut -f4)"
  case "$prefix" in
    done.) DONE=$((DONE + 1)) ;;
    empty.) EMPTY=$((EMPTY + 1)) ;;
    skip.|processed) SKIP=$((SKIP + 1)) ;;
    fail.) FAILS=$((FAILS + 1)); FAILED_UNITS+=("$unit"); dfx::log "FAIL $unit" ;;
    *) OTHER=$((OTHER + 1)); FAILED_UNITS+=("$unit"); dfx::log "NO-RESULT $unit (exit=$code)" ;;
  esac
done

dfx::log "SUMMARY source=$SOURCE types=$TYPES range=$START..$END"
dfx::log "SUMMARY total=$IDX done=$DONE empty=$EMPTY skip=$SKIP fail=$FAILS other=$OTHER"
if [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
