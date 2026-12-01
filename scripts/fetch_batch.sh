#!/usr/bin/env bash
# fetch_batch.sh - the orchestration tier of the darwin-fetcher pipeline.
#
# Matches (source, type) pairs against the full adapter matrix, then runs
# them old-fetch style: sources in parallel, units within one source
# strictly serial (so the per-source rate_limit.interval is honoured by a
# single wrapper/CLI process at a time). Checkpoint logic lives entirely
# in the wrapper tier; this script only matches, expands, groups and
# aggregates.
#
# Usage:
#   # Everything enabled: all sources, all types
#   fetch_batch.sh --start 2026-11-27 --end 2026-11-27
#
#   # Filter by source / type (comma lists; repeat-free)
#   fetch_batch.sh --source ftshare,tushare --start ... --end ...
#   fetch_batch.sh --no-source tickflow --start ... --end ...
#   fetch_batch.sh --types stock_daily,stock_snapshot --start ... --end ...
#   fetch_batch.sh --no-types stock_hist_1m --start ... --end ...
#
#   # Loop/hist types need symbols:
#   --symbols auto        from darwin-symbols (region derived from type name)
#   --symbols-file FILE   one symbol per line
#   --symbols "A,B,C"     comma-separated
#
# Options:
#   --source S1,S2     whitelist of sources (default: every configured source)
#   --no-source S3,S4  blacklist of sources
#   --types t1,t2      whitelist of types (default: every enabled type)
#   --no-types t3,t4   blacklist of types
#   --calendar EX      trading calendar for cross-section types
#                      (default: derived per type region: cn->SSE hk->HKEX us->NYSE)
#   --jobs N           max sources run in parallel (default 4; units inside a
#                      source are always serial)
#   --root DIR         data root (default .)
#   --overwrite        clear checkpoints before each unit
#   --dry-run          pass through to the wrapper tier
#   --csv              pass through to the wrapper tier
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed.
# Non-trading days in the range simply produce no units.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"

SOURCE_SPEC=""; NO_SOURCE=""; TYPES_SPEC=""; NO_TYPES=""
START=""; END=""; SYMBOLS_SPEC=""
CALENDAR=""; EXPLICIT_CALENDAR=0
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0

usage() {
  grep '^#' "$0" | sed 's/^# \{0,1\}//' >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE_SPEC="$2"; shift 2 ;;
    --no-source) NO_SOURCE="$2"; shift 2 ;;
    --types) TYPES_SPEC="$2"; shift 2 ;;
    --no-types) NO_TYPES="$2"; shift 2 ;;
    --start) START="$2"; shift 2 ;;
    --end) END="$2"; shift 2 ;;
    --symbols) SYMBOLS_SPEC="$2"; shift 2 ;;
    --calendar) CALENDAR="$2"; EXPLICIT_CALENDAR=1; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --overwrite) OVERWRITE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

[ -n "$START" ] && [ -n "$END" ] || { usage; exit 2; }
ROOT="$(cd "${ROOT:-.}" && pwd)"
WRAPPER="$SCRIPT_DIR/fetch_wrapper.sh"

comma_has() {  # <comma-list> <item> -> 0 if list is empty or contains item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  printf '%s\n' "$list" | tr ',' '\n' | grep -qFx "$item"
}

comma_rejects() {  # <comma-list> <item> -> 0 if list is empty or does NOT contain item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  ! printf '%s\n' "$list" | tr ',' '\n' | grep -qFx "$item"
}

# ---- region -> trading calendar (per type) ----
region_for_type() {  # <type> -> cn|hk|us
  case "$1" in
    stock_us_*|etf_us_*) printf 'us' ;;
    stock_hk_*|etf_hk_*) printf 'hk' ;;
    *) printf 'cn' ;;
  esac
}

calendar_for_type() {  # <type> -> exchange name
  if [ "$EXPLICIT_CALENDAR" -eq 1 ]; then
    printf '%s' "$CALENDAR"
    return 0
  fi
  case "$(region_for_type "$1")" in
    hk) printf 'HKEX' ;;
    us) printf 'NYSE' ;;
    *)  printf 'SSE' ;;
  esac
}

symbol_type_for_loop() {  # <loop name> -> darwin-symbols type
  case "$1" in
    *etf*) printf 'etf' ;;
    *index*) printf 'index' ;;   # D21: index codes come from darwin-symbols
    *) printf 'stock' ;;
  esac
}

# ---- match the full adapter matrix -> TSV lines "source<TAB>type<TAB>loop" ----
match_types() {
  dfx::py - <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_fetcher import config_loader

config_loader.load_config()
for source in config_loader.sources():
    for ftype in config_loader.list_types(source):
        cfg = config_loader.type_config(source, ftype) or {}
        enabled = bool(cfg.get("enabled", True))
        loop = cfg.get("loop", "") or ""
        print(f"{source}|{ftype}|{loop}|{int(enabled)}")
PYEOF
}

# ---- symbol lists for loop types (darwin-symbols) ----
load_symbols() {  # <type> <loop_name>
  if [ "$SYMBOLS_SPEC" = "auto" ]; then
    local region stype
    region="$(region_for_type "$1")"
    stype="$(symbol_type_for_loop "$2")"
    dfx::py - "$region" "$stype" <<'PYEOF'
import contextlib
import io
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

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

# ---- build the unit list: "source<TAB>type<TAB>extra-args..." ----
UNITS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
trap 'rm -f "$UNITS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

UNITS=0
while IFS='|' read -r src ftype loop enabled; do
  [ -n "$src" ] || continue
  comma_has "$SOURCE_SPEC" "$src" || continue
  comma_rejects "$NO_SOURCE" "$src" || continue
  comma_has "$TYPES_SPEC" "$ftype" || continue
  comma_rejects "$NO_TYPES" "$ftype" || continue
  if [ "$enabled" != "1" ]; then
    dfx::log "SKIP-TYPE $ftype: disabled"
    continue
  fi
  if [ -n "$loop" ]; then
    # One unit per symbol; the whole range goes into one call.
    syms="$(load_symbols "$ftype" "$loop")" || exit 2
    while IFS= read -r sym; do
      [ -n "$sym" ] || continue
      printf '%s|%s|--symbol %s --start-date %s --end-date %s\n' \
        "$src" "$ftype" "$sym" "$START" "$END" >> "$UNITS_FILE"
      UNITS=$((UNITS + 1))
    done <<< "$syms"
  else
    # Cross-section: one unit per trading day (calendar from the type region).
    CAL="$(calendar_for_type "$ftype")"
    days="$(dfx::py - "$START" "$END" "$CAL" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_calendar import trading_days_in_range

start, end, cal = sys.argv[1], sys.argv[2], sys.argv[3]
print("\n".join(sorted(trading_days_in_range(start, end, cal))))
PYEOF
    )" || exit 2
    while IFS= read -r day; do
      [ -n "$day" ] || continue
      printf '%s|%s|--date %s-%s-%s\n' "$src" "$ftype" \
        "${day:0:4}" "${day:4:2}" "${day:6:2}" >> "$UNITS_FILE"
      UNITS=$((UNITS + 1))
    done <<< "$days"
  fi
done < <(match_types) || exit 2

# shellcheck disable=SC2206  # word splitting is intentional here
SOURCES=($(cut -d'|' -f1 "$UNITS_FILE" | sort -u))
GROUP_COUNT=0
for _s in "${SOURCES[@]}"; do GROUP_COUNT=$((GROUP_COUNT + 1)); done
dfx::log "BATCH sources=[${SOURCES[*]}] $START..$END: $UNITS units in $GROUP_COUNT group(s), jobs=$JOBS"
[ "$UNITS" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# ---- per-source group: serial units, one background process per source ----
run_group() {  # <source>
  local src="$1" idx=0 out
  mkdir -p "$RESULTS_DIR/$src"
  while IFS='|' read -r u_src u_ftype u_extra; do
    [ "$u_src" = "$src" ] || continue
    idx=$((idx + 1))
    out="$RESULTS_DIR/$src/$idx.out"
    local extra=()
    [ "$OVERWRITE" -eq 1 ] && extra+=(--overwrite)
    [ "$CSV" -eq 1 ] && extra+=(--csv)
    [ "$DRY_RUN" -eq 1 ] && extra+=(--dry-run)
    # shellcheck disable=SC2086  # extra args are intentionally word-split
    bash "$WRAPPER" --source "$src" --type "$u_ftype" --root "$ROOT" \
      "${extra[@]}" $u_extra > "$out" 2>&1
    # Fall back to a synthetic record so units without a WRAPPER_RESULT line
    # (wrapper crash, signal) still surface in the aggregation.
    grep -a '^WRAPPER_RESULT' "$out" | tail -1 >> "$RESULTS_DIR/$src.agg" \
      || printf 'WRAPPER_RESULT\t-\t-\t%s/%s\n' "$u_ftype" "$u_extra" >> "$RESULTS_DIR/$src.agg"
  done < "$UNITS_FILE"
}

GPID=0
for src in "${SOURCES[@]}"; do
  # throttle at the source level
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do
    sleep 0.2
  done
  run_group "$src" &
done
wait

# ---- aggregate: prefix buckets per source and overall ----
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
      fail.) s_fail=$((s_fail + 1)); FAILED_UNITS+=("$unit"); dfx::log "FAIL $unit" ;;
      *) s_other=$((s_other + 1)); FAILED_UNITS+=("$unit"); dfx::log "NO-RESULT $unit (exit=$code)" ;;
    esac
  done < "$agg"
  dfx::log "SUMMARY source=$src total=$((s_done + s_empty + s_skip + s_fail + s_other)) done=$s_done empty=$s_empty skip=$s_skip fail=$s_fail other=$s_other"
  DONE=$((DONE + s_done)); EMPTY=$((EMPTY + s_empty)); SKIP=$((SKIP + s_skip))
  FAILS=$((FAILS + s_fail)); OTHER=$((OTHER + s_other))
done

dfx::log "SUMMARY total=$UNITS done=$DONE empty=$EMPTY skip=$SKIP fail=$FAILS other=$OTHER"
if [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
