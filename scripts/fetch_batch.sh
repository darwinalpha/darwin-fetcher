#!/usr/bin/env bash
#scripts/fetch_batch.sh
# fetch_batch.sh - the orchestration tier of the darwin-fetcher pipeline.
#
# Matches (source, type) pairs against the full adapter matrix, expands them
# into a flat task list, groups by source, then runs each group through the
# unified worker_run executor: sources in parallel, units within one source
# strictly serial (so the per-source rate_limit.interval is honoured by a
# single wrapper/CLI process at a time). Checkpoint logic lives entirely
# in the wrapper tier; this script only expands, groups, executes and
# aggregates. Expansion is a pure function (see lib/batch.sh, D24).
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
#   # Loop/hist types resolve symbols at run time:
#   --symbols auto        from darwin-symbols (region derived from type name)
#   --symbols-file FILE   one symbol per line
#   --symbols "A,B,C"     comma-separated
#
# Options:
#   --source S1,S2     whitelist of sources (default: every configured source)
#   --no-source S3,S4  blacklist of sources
#   --types t1,t2      whitelist of types (default: every enabled type)
#   --no-types t3,t4   blacklist of types
#   --cat c1,c2        whitelist of categories (daily|hist|single|meta|snapshot)
#   --no-cat c3,c4     blacklist of categories
#   --date D[,D2,...]  run these dates (mutually exclusive with --start/--end;
#                      defaults to the last trading day)
#   --start YYYY-MM-DD start of range (default 1990-12-19)
#   --end YYYY-MM-DD   end of range (default previous trading day)
#   --limit N          cap per cat: daily/single/snapshot -> date count
#                      (limit-outer), hist/meta -> item count (limit-inner)
#   --limit-outer N    max dates that actually ran an inner unit
#   --limit-inner N    max items per date that actually ran
#   --calendar EX      trading calendar for cross-section types
#                      (default: derived per type region: cn->SSE hk->HKEX us->NYSE)
#   --jobs N           max sources run in parallel (default 4; units inside a
#                      source are always serial)
#   --root DIR         data root (default .)
#   --clean            clean each unit via the fetch-done consumer as soon as
#                      it is fetched (default ON; see below)
#   --no-clean         fetch only; leave cleaning to clean_batch.sh / a later
#                      clean_consumer.sh sweep
#   --overwrite        clear checkpoints before each unit
#   --dry-run          pass through to the wrapper tier (implies --no-clean:
#                      dry-run emits no events, so there is nothing to clean)
#   --csv              pass through to the wrapper tier
#   --print-tasks      print the expanded group-level task list
#                      (source|cat|type|date_args|item_args|exchange) to stdout and exit
#                      without executing anything
#
# Cleaning (default): the batch exports DFX_EVENT_QUEUE_DIR=$ROOT/data/queue/
# fetch-done so each wrapper emits a fetch-done event on a `done.` checkpoint,
# then drains that queue inline via scripts/utils/clean_consumer.sh after every
# fetched unit. Cleaning therefore keeps pace with fetching in the same run;
# batch-vs-consumer races are harmless (the freshness gate skips an already
# fresh unit). Use --no-clean when a downstream stage should own the trigger.
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed.
# Non-trading days in the range simply produce no units.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/batch.sh
. "$SCRIPT_DIR/lib/batch.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"

SOURCE_SPEC=""; NO_SOURCE=""; TYPES_SPEC=""; NO_TYPES=""
CAT_SPEC=""; NO_CAT=""
DATE_SPEC=""; START=""; END=""; SYMBOLS_SPEC=""
LIMIT=""; LIMIT_OUTER=""; LIMIT_INNER=""
CALENDAR=""; EXPLICIT_CALENDAR=0
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0; PRINT_TASKS=0
# Clean-as-you-fetch is ON by default (D25 consumer); --no-clean disables it.
CLEAN=1

usage() {
  grep '^#' "$0" | sed 's/^# \{0,1\}//' >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source) SOURCE_SPEC="$2"; shift 2 ;;
    --no-source) NO_SOURCE="$2"; shift 2 ;;
    --types) TYPES_SPEC="$2"; shift 2 ;;
    --no-types) NO_TYPES="$2"; shift 2 ;;
    --cat) CAT_SPEC="$2"; shift 2 ;;
    --no-cat) NO_CAT="$2"; shift 2 ;;
    --date) DATE_SPEC="$2"; shift 2 ;;
    --start) START="$2"; shift 2 ;;
    --end) END="$2"; shift 2 ;;
    --symbols) SYMBOLS_SPEC="$2"; shift 2 ;;
    --calendar) CALENDAR="$2"; EXPLICIT_CALENDAR=1; shift 2 ;;
    --limit) LIMIT="$2"; shift 2 ;;
    --limit-outer) LIMIT_OUTER="$2"; shift 2 ;;
    --limit-inner) LIMIT_INNER="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --clean) CLEAN=1; shift ;;
    --no-clean) CLEAN=0; shift ;;
    --overwrite) OVERWRITE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --csv) CSV=1; shift ;;
    --print-tasks) PRINT_TASKS=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

# Date resolution (§11.24): --date and --start/--end are mutually exclusive;
# --date defaults to the last trading day; start defaults to 1990-12-19 (SSE
# first session); end defaults to the previous trading day. Dates are carried
# to expansion as a range; per-type calendars are resolved at execution time.
if [ -n "$DATE_SPEC" ]; then
  if [ -n "$START" ] || [ -n "$END" ]; then
    dfx::log::error "--date is mutually exclusive with --start/--end"
    usage
    exit 2
  fi
  # A single date or a comma list; hist rows get the point range
  # (--start-date D --end-date D), daily/single/meta/snapshot get --date D.
  START="$DATE_SPEC"
  END="$DATE_SPEC"
else
  [ -z "$START" ] && START="1990-12-19"
  [ -z "$END" ] && END="$(dfx::batch::last_trading_day default)"
  [ -n "$START" ] && [ -n "$END" ] || { usage; exit 2; }
fi

# --limit maps to the primary dimension per cat (§11.24), unless the explicit
# outer/inner limit is given (old-fetch cli_resolve_limits: explicit wins).
if [ -n "$LIMIT" ]; then
  case "$CAT_SPEC" in
    *hist*|*meta*) [ -z "$LIMIT_INNER" ] && LIMIT_INNER="$LIMIT" ;;
    *)            [ -z "$LIMIT_OUTER" ] && LIMIT_OUTER="$LIMIT" ;;
  esac
fi
ROOT="$(cd "${ROOT:-.}" && pwd)"
WRAPPER="$SCRIPT_DIR/fetch_wrapper.sh"
CONSUMER="$SCRIPT_DIR/utils/clean_consumer.sh"

# Business logging: leveled + persisted under $ROOT/logs. --print-tasks stays
# stderr-only so pure expansion writes nothing to disk.
if [ "$PRINT_TASKS" -eq 1 ]; then
  dfx::log::init --root "$ROOT" --name fetch-batch --stderr-only || true
else
  dfx::log::init --root "$ROOT" --name fetch-batch || true
fi

# D25 default-on: the batch owns the fetch-done queue so wrappers emit events
# (they no-op when unset) and the consumer can clean each unit as it lands.
# --no-clean / --dry-run restore fetch-only behaviour. An explicit
# DFX_EVENT_QUEUE_DIR still wins, so embeddings can point at a shared spool.
if [ "$CLEAN" -eq 1 ] && [ "$DRY_RUN" -eq 0 ]; then
  DFX_EVENT_QUEUE_DIR="${DFX_EVENT_QUEUE_DIR:-$ROOT/data/queue/fetch-done}"
  export DFX_EVENT_QUEUE_DIR
else
  CLEAN=0
fi
export CLEAN

# ---- 1. pure expansion (stdout: source|cat|type|date_args|item_args|exchange) ----
TASKS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
trap 'rm -f "$TASKS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

dfx::batch::expand \
  "$SOURCE_SPEC" "$NO_SOURCE" "$TYPES_SPEC" "$NO_TYPES" \
  "$CAT_SPEC" "$NO_CAT" "$START" "$END" "$CALENDAR" "$EXPLICIT_CALENDAR" \
  "$DATE_SPEC" \
  > "$TASKS_FILE" || exit 2

CONFIG_SKIPS="${DFX_CONFIG_SKIPS:-0}"

if [ "$PRINT_TASKS" -eq 1 ]; then
  cat "$TASKS_FILE"
  exit 0
fi

UNITS=0
while IFS= read -r line; do
  [ -n "$line" ] && UNITS=$((UNITS + 1))
done < "$TASKS_FILE"

# shellcheck disable=SC2206  # word splitting is intentional here
SOURCES=($(cut -d'|' -f1 "$TASKS_FILE" | sort -u))
GROUP_COUNT=${#SOURCES[@]}
dfx::log "BATCH sources=[${SOURCES[*]}] $START..$END: $UNITS units in $GROUP_COUNT group(s), jobs=$JOBS, config_skips=$CONFIG_SKIPS"
[ "$UNITS" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# ---- 2. one serial group per source, groups run through worker_run ----
# fetch_wrapper.sh emits WRAPPER_RESULT as its last stdout line. The handler
# receives ONE group-level task row (source|cat|type|date_args|item_args|
# exchange) and expands it at run time (§11.24): dates (outer) come from the
# row's exchange calendar or the --date list, items (inner) from the runtime
# provider. The
# outer loop counts only dates that actually ran an inner unit; the inner loop
# skips already-processed items and counts only real executions. Limits apply
# at expansion time: limit_outer caps dates-with-work, limit_inner caps items
# per date. Exit code classification is left to worker_run.
fetch_run_unit() {  # <src> <ftype> <unit_args...>
  local src="$1" ftype="$2"; shift 2
  local unit_key="${src}_${ftype}"
  local prev=""
  for a in "$@"; do
    case "$prev" in
      --date|--symbol|--index) unit_key="${unit_key}_${a}" ;;
    esac
    prev="$a"
  done
  local task_id="${src}/${ftype}"
  prev=""
  for a in "$@"; do
    case "$prev" in
      --date|--symbol|--index) task_id="${task_id}@${a}" ;;
    esac
    prev="$a"
  done
  # Every executed wrapper call is one expanded unit; its WRAPPER_RESULT (or
  # a synthetic record) lands in $src.agg, which is what the SUMMARY counts.
  local out="$RESULTS_DIR/group.${src}.${unit_key}.out"
  local extra_args=()
  [ "$OVERWRITE" -eq 1 ] && extra_args+=(--overwrite)
  [ "$CSV" -eq 1 ] && extra_args+=(--csv)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)
  # shellcheck disable=SC2086  # "$@" is an intentional word list
  bash "$WRAPPER" --source "$src" --type "$ftype" --root "$ROOT" \
    "${extra_args[@]}" "$@" > "$out" 2>&1
  local rc=$?

  # Append the wrapper's WRAPPER_RESULT line; a unit that crashed without
  # emitting one (signal / hard error) still surfaces as a synthetic record
  # so the aggregation sees every executed unit. (A pipe exit code is tail's,
  # so capture the grep output first instead of testing the pipeline.)
  local wres
  wres="$(grep -a '^WRAPPER_RESULT' "$out" | tail -1 || true)"
  if [ -n "$wres" ]; then
    printf '%s\n' "$wres" >> "$RESULTS_DIR/$src.agg"
  else
    printf 'WRAPPER_RESULT\t-\t-\t%s\n' "$task_id" >> "$RESULTS_DIR/$src.agg"
  fi

  # D25 default-on: a successful unit wrote a `done.` record and emitted its
  # fetch-done event, so drain it through the consumer now. --max 1 keeps one
  # fetch unit -> one clean unit; the final sweep picks up anything left by a
  # concurrent group. Consumer failures are job-level (parked) and never
  # change the fetch unit's exit code.
  if [ "$CLEAN" -eq 1 ]; then
    case "$rc" in
      0|6)
        bash "$CONSUMER" --queue "$DFX_EVENT_QUEUE_DIR" --root "$ROOT" --max 1 \
          >"$RESULTS_DIR/$src.clean.$unit_key.log" 2>&1 || true
        ;;
    esac
  fi
  return "$rc"
}

# Expand one row's date_args into outer dates. hist rows carry a range
# (--start-date/--end-date) that is ONE outer (the wrapper takes the whole
# range per symbol); other rows carry --date D (a comma list is legal), one
# date per outer. Echoes one line per outer date (compact YYYY-MM-DD).
fetch_expand_dates() {  # <date_args> <ftype> <exchange>
  local date_args="$1" ftype="$2" cal="${3:-}"
  case "$date_args" in
    *--start-date*)
      local s e
      s="$(printf '%s' "$date_args" | sed -n 's/.*--start-date \([^ ]*\).*/\1/p')"
      e="$(printf '%s' "$date_args" | sed -n 's/.*--end-date \([^ ]*\).*/\1/p')"
      # The task row carries the resolved calendar; only legacy rows without
      # the 6th column fall back to type-name derivation.
      [ -n "$cal" ] || cal="$(dfx::batch::calendar_for_type "$ftype" "$EXPLICIT_CALENDAR" "$CALENDAR")"
      dfx::batch::trading_days "$s" "$e" "$cal"
      ;;
    *)
      printf '%s' "$date_args" | sed 's/^--date //' | tr ',' '\n'
      ;;
  esac
}

# Expand one row's item_args into inner items (the loop provider or an
# explicit list). A row with no item_args has no inner dimension (daily/meta/
# snapshot); echo nothing. --symbols auto|FILE|LIST feeds the provider.
fetch_expand_items() {  # <ftype> <item_args>
  local ftype="$1" item_args="$2"
  [ -n "$item_args" ] || return 0
  # A user-supplied list wins over the provider (--symbols "A,B" or a FILE);
  # otherwise load_symbols resolves auto via darwin-symbols.
  if [ -n "$SYMBOLS_SPEC" ] && [ "$SYMBOLS_SPEC" != "auto" ]; then
    if [ -f "$SYMBOLS_SPEC" ]; then
      grep -v '^\s*$' "$SYMBOLS_SPEC" | grep -v '^\s*#'
    else
      printf '%s\n' "$SYMBOLS_SPEC" | tr ',' '\n'
    fi
    return 0
  fi
  local loop
  loop="$(dfx::py - "$ftype" <<'PYEOF'
import sys
from darwin_fetcher import config
config.load_config()
cfg = config.type_config(sys.argv[1], sys.argv[1])
print(cfg.get("loop", "") if cfg else "")
PYEOF
)"
  # The item provider needs the type's loop function; fall back to auto
  # resolution when the config lookup returns empty (sources declare it in
  # their adapter defaults, which type_config already merges).
  dfx::batch::load_symbols "$ftype" "$loop" "auto"
}

fetch_unit_handler() {  # <task_id> <task_line>
  local task_id="$1" line="$2"
  local src cat ftype date_args item_args exchange
  IFS='|' read -r src cat ftype date_args item_args exchange <<< "$line"

  local outer_cnt=0 date_hit inner_cnt item rc
  local -a dates items
  mapfile -t dates < <(fetch_expand_dates "$date_args" "$ftype" "$exchange")
  mapfile -t items < <(fetch_expand_items "$ftype" "$item_args")

  for date in "${dates[@]:-}"; do
    [ -n "$date" ] || continue
    date_hit=0; inner_cnt=0
    if [ ${#items[@]} -eq 0 ]; then
      # No inner dimension: one wrapper call per date (daily/meta/snapshot).
      fetch_run_unit "$src" "$ftype" "--date" "$date"
      rc=$?
      case "$rc" in
        5|6) : ;;                       # skip/processed: not a real run
        *) date_hit=1 ;;
      esac
    else
      for item in "${items[@]}"; do
        [ -n "$item" ] || continue
        fetch_run_unit "$src" "$ftype" "--date" "$date" "--${item_args#--}" "$item"
        rc=$?
        case "$rc" in
          5|6) : ;;                     # skip/processed: not a real run
          *)
            inner_cnt=$((inner_cnt + 1))
            date_hit=1
            ;;
        esac
        if [ -n "$LIMIT_INNER" ] && [ "$inner_cnt" -ge "$LIMIT_INNER" ]; then
          break
        fi
      done
    fi
    if [ "$date_hit" -gt 0 ]; then
      outer_cnt=$((outer_cnt + 1))
    fi
    if [ -n "$LIMIT_OUTER" ] && [ "$outer_cnt" -ge "$LIMIT_OUTER" ]; then
      break
    fi
  done
}
export -f fetch_unit_handler
export WRAPPER CONSUMER ROOT RESULTS_DIR OVERWRITE CSV DRY_RUN SYMBOLS_SPEC
export LIMIT_OUTER LIMIT_INNER

run_group() {  # <source>
  local src="$1" group_file="$RESULTS_DIR/$src.tasks"
  : > "$RESULTS_DIR/$src.agg"
  awk -F'|' -v s="$src" '$1 == s' "$TASKS_FILE" > "$group_file"
  # fetch: max-parallel=1 (per-source serial). skip-codes 5(skip)/6(processed)
  # are not failures; no max-failures so one flaky source cannot abort all.
  declare -A STATS=()
  dfx::worker::run "$group_file" fetch_unit_handler 1 STATS "5,6"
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

# Final consumer sweep: drains any events left pending when groups finished
# mid-lease, and settles jobs whose per-unit drain hit a concurrent lease.
if [ "$CLEAN" -eq 1 ]; then
  bash "$CONSUMER" --queue "$DFX_EVENT_QUEUE_DIR" --root "$ROOT" \
    >"$RESULTS_DIR/clean.final.log" 2>&1 || true
  tail -1 "$RESULTS_DIR/clean.final.log" >&2 || true
fi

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

dfx::log "SUMMARY total=$((DONE + EMPTY + SKIP + FAILS + OTHER)) done=$DONE empty=$EMPTY skip=$SKIP fail=$FAILS other=$OTHER config_skip=$CONFIG_SKIPS"
if [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log::error "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
