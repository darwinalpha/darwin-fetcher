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
#   fetch_batch.sh --start-date 2026-11-27 --end-date 2026-11-27
#
#   # Filter by source / type (comma lists; repeat-free)
#   fetch_batch.sh --source ftshare,tushare --start-date ... --end-date ...
#   fetch_batch.sh --no-source tickflow --start-date ... --end-date ...
#   fetch_batch.sh --types stock_daily,stock_snapshot --start-date ... --end-date ...
#   fetch_batch.sh --no-types stock_hist_1m --start-date ... --end-date ...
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
#   --date D[,D2,...]  run these dates (mutually exclusive with --start-date/--end-date
#                      and --month/--last-month; defaults to last trading day)
#   --start-date YYYY-MM-DD  start of range (default 1990-12-19)
#   --end-date YYYY-MM-DD    end of range (default previous trading day)
#   --month YYYY-MM    run one calendar month (expands to its first/last day)
#   --last-month       shorthand for the previous calendar month
#   --limit N          cap per cat: daily/single/snapshot -> date count
#                      (limit-outer), hist/meta -> item count (limit-inner)
#   --limit-outer N    max dates that actually ran an inner unit
#   --limit-inner N    max items per date that actually ran
#   --calendar EX      trading calendar for cross-section types
#                      (default: derived per type region: cn->SSE hk->HKEX us->NYSE)
#   --jobs N           max sources run in parallel (default 4; units inside a
#                      source are always serial)
#   --sleep SEC        pause between units (rate control; 0 = no pause)
#   --max-failures N   stop the remaining items of a date once N of them failed
#   --skip-non-trading-day
#                      skip a requested --date that is not a trading day for that
#                      row's calendar (default: run it and let the adapter decide)
#   --proxy URL        export HTTP(S)_PROXY / ALL_PROXY for the fetch processes
#   --no-worker        do not start the resident python worker; every unit pays
#                      a cold `darwin-fetch` start (the pre-worker behaviour)
#   --worker-max-units N
#                      recycle the worker after N requests (default 500)
#   --worker-max-age S recycle the worker after S seconds (default 1800)
#   --worker-handler M:F
#                      which handler the worker serves (default
#                      darwin_fetcher.worker:handle; other stages pass theirs)
#   --root DIR         data root (default .)
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   --clean            clean each unit via the fetch-done consumer as soon as
#                      it is fetched (default ON; see below)
#   --no-clean         fetch only; leave cleaning to clean_batch.sh / a later
#                      clean_consumer.sh sweep
#   --no-prefilter     run every item even when its checkpoint is terminal
#                      (default: skip finished symbols without spawning a wrapper)
#   --overwrite        clear checkpoints before each unit
#   --notify          send WeCom notification (needs WX_ROBOT_KEY)
#   --dry-run          pass through to the wrapper tier (implies --no-clean:
#                      dry-run emits no events, so there is nothing to clean)
#   --csv              pass through to the wrapper tier
#   --print-tasks      print the expanded group-level task list
#                      (source|cat|type|date_args|item_args|exchange|loop) to stdout and exit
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
# shellcheck source=lib/done.sh
. "$SCRIPT_DIR/lib/done.sh"   # checkpoint paths + commit_unit (B5/B1 batch tiers)
# shellcheck source=lib/events.sh
. "$SCRIPT_DIR/lib/events.sh" # commit_unit emits the fetch-done event (D25)
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"
# shellcheck source=lib/stats.sh
. "$SCRIPT_DIR/lib/stats.sh"
# Interrupt/terminate must still reach the operator (a killed cron run that
# says nothing is indistinguishable from a silent failure).
# Stop background source groups BEFORE the EXIT trap removes RESULTS_DIR:
# otherwise an in-flight fetch_unit_handler keeps writing into a deleted temp
# dir and floods stderr with "No such file or directory".
dfx::batch::stop_bg() {
  local pid="" had=0
  for pid in $(jobs -pr); do
    had=1
    kill "$pid" 2>/dev/null || true
  done
  [ "$had" -eq 1 ] && wait 2>/dev/null || true
}
trap 'dfx::batch::stop_bg; dfx::worker::stop_stage; dfx::stats::on_signal INT' INT
trap 'dfx::batch::stop_bg; dfx::worker::stop_stage; dfx::stats::on_signal TERM' TERM
# shellcheck source=lib/notify.sh
. "$SCRIPT_DIR/lib/notify.sh"

SOURCE_SPEC=""; NO_SOURCE=""; TYPES_SPEC=""; NO_TYPES=""
CAT_SPEC=""; NO_CAT=""
DATE_SPEC=""; START=""; END=""; SYMBOLS_SPEC=""
MONTH_SPEC=""; LAST_MONTH=0
LIMIT=""; LIMIT_OUTER=""; LIMIT_INNER=""
CALENDAR=""; EXPLICIT_CALENDAR=0
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; OVERWRITE=0; DRY_RUN=0; CSV=0; PRINT_TASKS=0; TEST_DIR=""
# Clean-as-you-fetch is ON by default (D25 consumer); --no-clean disables it.
CLEAN=1

usage() {
  # Only the leading comment block is the user-facing help; inline comments
  # further down are implementation notes and must not leak into it.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

# Declarative CLI spec via the shared dfx::cli helper. One declaration replaces
# a hand-written while/case loop; help, mutex and flag folding come from
# common.sh. Option names map straight to the vars the tiers consume.
dfx::dsh::use datetime || {
  dfx::log::error "darwin-shell datetime module unavailable; set DARWIN_SH_LIB_DIR"
  exit 2
}

# Original argv, for the records written by --fetch-batch: those units were
# produced by THIS command, not by a per-unit wrapper, so the done record's
# `cmd` must say so (rebuilt=0 means "this invocation did it").
ORIG_SCRIPT="${BASH_SOURCE[0]}"
ORIG_ARGS=("$@")

# Flag pairs use distinct targets (dsh::cli::flag only writes `true`), then
# dfx::cli::finish folds them into the integer vars below.
# PREFILTER_OFF is the *folded* name (finish strips _FLAG), so it starts at 0
# too: `set -u` would otherwise abort when --no-prefilter is absent.
CLEAN_ON=0; CLEAN_OFF=0; LAST_MONTH_FLAG=0
PREFILTER_OFF=0; PREFILTER_OFF_FLAG=0
# `set -u`: every value flag needs an initial value, and `PROXY` is read in the
# export block even when the flag is absent.
SKIP_NON_TD=0; SKIP_NON_TD_FLAG=0
# Resident worker: on by default (it only shortens the python call; the wrapper
# keeps the checkpoint), off with --no-worker.
WORKER=1; NO_WORKER=0; NO_WORKER_FLAG=0
WORKER_MAX_UNITS="${WORKER_MAX_UNITS:-500}"
WORKER_MAX_AGE="${WORKER_MAX_AGE:-1800}"
WORKER_HANDLER="${WORKER_HANDLER:-darwin_fetcher.worker:handle}"
WORKER_DIR=""
SLEEP_SEC=""     # empty = derive from the types' rate_limit.interval; explicit 0 disables
MAX_FAILURES=""
PROXY=""
OVERWRITE_FLAG=0; DRY_RUN_FLAG=0; CSV_FLAG=0; PRINT_TASKS_FLAG=0

dfx::cli::begin fetch_batch
dfx::cli::value fetch_batch source --into SOURCE_SPEC --help 'Whitelist of sources'
dfx::cli::value fetch_batch no-source --into NO_SOURCE --help 'Blacklist of sources'
dfx::cli::value fetch_batch types --into TYPES_SPEC --help 'Whitelist of types'
dfx::cli::value fetch_batch no-types --into NO_TYPES --help 'Blacklist of types'
dfx::cli::value fetch_batch cat --into CAT_SPEC --help 'Category whitelist'
dfx::cli::value fetch_batch no-cat --into NO_CAT --help 'Category blacklist'
dfx::cli::value fetch_batch date --into DATE_SPEC --help 'Run these dates (comma list)'
dfx::cli::value fetch_batch start-date --into START --help 'Range start YYYY-MM-DD'
dfx::cli::value fetch_batch end-date --into END --help 'Range end YYYY-MM-DD'
dfx::cli::value fetch_batch month --into MONTH_SPEC --help 'Run one month YYYY-MM'
dfx::cli::flag  fetch_batch last-month --into LAST_MONTH_FLAG --help 'Run the previous month'
dfx::cli::value fetch_batch symbols --into SYMBOLS_SPEC --help 'auto|FILE|comma-list'
dfx::cli::value fetch_batch calendar --into CALENDAR --help 'Explicit trading calendar'
dfx::cli::value fetch_batch limit --into LIMIT --help 'Limit per category'
dfx::cli::value fetch_batch limit-outer --into LIMIT_OUTER --help 'Max dates with work'
dfx::cli::value fetch_batch limit-inner --into LIMIT_INNER --help 'Max items per date'
dfx::cli::value fetch_batch jobs --into JOBS --help 'Parallel source groups'
dfx::cli::value fetch_batch sleep --into SLEEP_SEC --help 'Pause between units (seconds)'
dfx::cli::value fetch_batch max-failures --into MAX_FAILURES --help 'Failures per date before skipping the rest'
dfx::cli::value fetch_batch proxy --into PROXY --help 'Proxy URL for fetch processes'
dfx::cli::value fetch_batch root --into ROOT --help 'Data root'
dfx::cli::value fetch_batch test --into TEST_DIR --help 'Isolated sandbox root (implies --root; full data+run isolation)'
dfx::cli::flag  fetch_batch clean --into CLEAN_ON --help 'Clean as you fetch (default)'
dfx::cli::flag  fetch_batch no-clean --into CLEAN_OFF --help 'Fetch only'
dfx::cli::flag  fetch_batch no-prefilter --into PREFILTER_OFF_FLAG --help 'Do not skip finished symbols'
dfx::cli::flag  fetch_batch skip-non-trading-day --into SKIP_NON_TD_FLAG --help 'Skip a --date that is not a trading day'
dfx::cli::flag  fetch_batch no-worker --into NO_WORKER_FLAG --help 'Disable the resident python worker'
dfx::cli::value fetch_batch worker-handler --into WORKER_HANDLER --help 'Worker handler module:function (default: darwin_fetcher.worker:handle)'
dfx::cli::value fetch_batch worker-max-units --into WORKER_MAX_UNITS --help 'Recycle the worker after N requests'
dfx::cli::value fetch_batch worker-max-age --into WORKER_MAX_AGE --help 'Recycle the worker after S seconds'
dfx::cli::flag  fetch_batch overwrite --into OVERWRITE_FLAG --help 'Clear checkpoints'
dfx::cli::flag  fetch_batch dry-run --into DRY_RUN_FLAG --help 'No SDK call or writes'
dfx::cli::flag  fetch_batch csv --into CSV_FLAG --help 'Write CSV alongside parquet'
dfx::cli::flag  fetch_batch print-tasks --into PRINT_TASKS_FLAG --help 'Print task rows and exit'
# --start-date/--end-date are one range (both together), so they must not be
# mutually exclusive with each other -- only with point-date and month forms.
dfx::cli::mutex fetch_batch date start-date
dfx::cli::mutex fetch_batch date end-date
dfx::cli::mutex fetch_batch date month last-month
dfx::cli::mutex fetch_batch month last-month
dfx::cli::mutex fetch_batch start-date month last-month
dfx::cli::mutex fetch_batch end-date month last-month

dfx::cli::flag  fetch_batch notify --into NOTIFY_FLAG --help 'Send WeCom notification'
dfx::cli::finish fetch_batch usage \
  NOTIFY_FLAG CLEAN_ON CLEAN_OFF LAST_MONTH_FLAG PREFILTER_OFF_FLAG \
  SKIP_NON_TD_FLAG NO_WORKER_FLAG WORKER_HANDLER OVERWRITE_FLAG DRY_RUN_FLAG CSV_FLAG \
  PRINT_TASKS_FLAG \
  -- "$@" || exit $?
# dfx::cli::finish folds every listed flag var from the dsh literal `true` to
# `1` (in place when the name has no `_FLAG` suffix), so the folded value --
# not `true` -- is what the tier must compare against. Comparing to `true`
# here silently ignored --no-clean and --clean alike.
[ "$CLEAN_ON" = 1 ] && CLEAN=1
[ "$CLEAN_OFF" = 1 ] && CLEAN=0
# Pre-filter finished symbols (B5): on by default, the biggest win on reruns.
PREFILTER=1
# finish folds PREFILTER_OFF_FLAG -> PREFILTER_OFF (it strips the suffix), the
# same pitfall the notify flag hit: compare the FOLDED name, not the _FLAG one.
[ "$PREFILTER_OFF" = 1 ] && PREFILTER=0
[ "$SKIP_NON_TD_FLAG" = 1 ] && SKIP_NON_TD=1
[ "$NO_WORKER" = 1 ] && WORKER=0

# ---- operator switches -----------------------------------------------------
case "$SLEEP_SEC" in
  ''|*[!0-9.]*) [ -z "$SLEEP_SEC" ] || { dfx::log::error "--sleep needs seconds (e.g. 0.5)"; usage; exit 2; } ;;
esac
case "$MAX_FAILURES" in
  ''|*[!0-9]*) [ -z "$MAX_FAILURES" ] || { dfx::log::error "--max-failures needs a count"; usage; exit 2; } ;;
esac
if [ -n "$PROXY" ]; then
  # The cheap, adapter-agnostic way: every SDK here ultimately honours the
  # standard proxy variables (requests/urllib/yfinance/websocket clients).
  export HTTP_PROXY="$PROXY" HTTPS_PROXY="$PROXY" ALL_PROXY="$PROXY"
  export http_proxy="$PROXY" https_proxy="$PROXY" all_proxy="$PROXY"
  dfx::log "PROXY enabled for fetch processes"
fi
[ -n "$CALENDAR" ] && EXPLICIT_CALENDAR=1

# --month / --last-month resolve to a concrete [start, end] range before the
# normal date handling. Both use darwin-shell's portable date helpers: no
# GNU-only `date -d` in the shell tier (BSD/macOS fall back inside the library).
if [ "$LAST_MONTH" -eq 1 ]; then
  local_today="$(dsh::datetime::today)" || exit 2
  shifted="$(dsh::datetime::add "$local_today" "-1 month")" || exit 2
  MONTH_SPEC="${shifted:0:7}"
fi
if [ -n "$MONTH_SPEC" ]; then
  if ! range="$(dsh::datetime::month_range "$MONTH_SPEC")"; then
    dfx::log::error "invalid --month: $MONTH_SPEC (expected YYYY-MM)"
    usage
    exit 2
  fi
  START="$(printf '%s\n' "$range" | sed -n '1p')"
  END="$(printf '%s\n' "$range" | sed -n '2p')"
fi

# Date resolution (§11.24): --date and --start-date/--end-date are mutually exclusive;
# --date defaults to the last trading day; start defaults to 1990-12-19 (SSE
# first session); end defaults to the previous trading day. Dates are carried
# to expansion as a range; per-type calendars are resolved at execution time.
if [ -n "$DATE_SPEC" ]; then
  if [ -n "$START" ] || [ -n "$END" ]; then
    dfx::log::error "--date is mutually exclusive with --start-date/--end-date"
    usage
    exit 2
  fi
  # A single date or a comma list; hist rows get the point range
  # (--start-date D --end-date D), daily/single/meta/snapshot get --date D.
  START="$DATE_SPEC"
  END="$DATE_SPEC"
else
  [ -z "$START" ] && START="1990-12-19"
  # --end-date stays empty on purpose: its default is per exchange (each market's
  # own previous session), so expansion resolves it per row calendar.
  [ -n "$START" ] || { usage; exit 2; }
fi

# --limit maps to the primary dimension per task row's cat (§11.24), resolved
# in fetch_unit_handler where the row's actual cat is known. Mapping here from
# CAT_SPEC alone was wrong for `--types stock_hist_5m --limit 1` (no --cat:
# CAT_SPEC is empty, so it became LIMIT_OUTER=1, which cannot cap a hist row's
# symbol/inner loop). Explicit --limit-outer / --limit-inner still win there.
# --test DIR (full isolation) and --root are mutually exclusive; --test owns
# both the data root and every run-side path (logs/tmp/queue/locks/worker).
# Resolve it BEFORE load_paths so the exported sandbox paths are preserved.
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
# Git Bash hands /d/... paths to Windows Python, which reads them as D:\d\....
ROOT="$(dfx::path::native "$ROOT")"
dfx::config::load_paths "$ROOT" || true
WRAPPER="$SCRIPT_DIR/fetch_wrapper.sh"
CONSUMER="$SCRIPT_DIR/utils/clean_consumer.sh"

# Business logging: leveled + persisted under $DFX_RUN_DIR/logs. --print-tasks stays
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
  DFX_EVENT_QUEUE_DIR="${DFX_EVENT_QUEUE_DIR:-${DFX_RUN_DIR:-$ROOT/run}/queue/fetch-done}"
  export DFX_EVENT_QUEUE_DIR
else
  CLEAN=0
  unset DFX_EVENT_QUEUE_DIR
fi
export CLEAN

# ---- 1. pure expansion (stdout: source|cat|type|date_args|item_args|exchange|loop) ----
TASKS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
trap 'dfx::batch::stop_bg; dfx::worker::stop_stage; rm -f "$TASKS_FILE"; rm -rf "$RESULTS_DIR"' EXIT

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
# --jobs caps parallel source groups, not units within one source (always 1).
# Report the effective parallelism so a single-source run does not imply 4 workers.
ACTIVE_JOBS=$JOBS
[ "$ACTIVE_JOBS" -gt "$GROUP_COUNT" ] && ACTIVE_JOBS=$GROUP_COUNT
dfx::log "BATCH sources=[${SOURCES[*]}] $START..${END:-<per-calendar>}: $UNITS units in $GROUP_COUNT group(s), jobs=$ACTIVE_JOBS (max=$JOBS), config_skips=$CONFIG_SKIPS"
[ "$UNITS" -eq 0 ] && { dfx::log "nothing to do"; exit 0; }

# Pacing lives here, after each unit, so it works with AND without the worker.
# The SDK tier no longer sleeps before calls. Resolve every (source,type)'s
# interval ONCE into a file; each unit then uses its OWN type's value (a batch
# can mix a 6 s source with a 0.5 s source). Explicit --sleep overrides all.
TYPE_INTERVAL_FILE="$RESULTS_DIR/type_interval.tsv"
: > "$TYPE_INTERVAL_FILE"
if [ -z "$SLEEP_SEC" ]; then
  dfx::py - "${SOURCES[*]}" "${TYPES_SPEC:-}" > "$TYPE_INTERVAL_FILE" <<'PYEOF' || : > "$TYPE_INTERVAL_FILE"
import sys
from darwin_fetcher import config

# Windows python prints CRLF; sleep would then see "6\r" and fail.
sys.stdout.reconfigure(newline="\n")
config.load_config()
# Accept both comma- and space-separated args: the shell passes SOURCES
# space-joined via "${SOURCES[*]}", while TYPES_SPEC is comma-joined. Splitting
# on commas alone turned "baostock tushare" into one bogus source name, which
# yielded interval=0 and an unmatched lookup downstream (empty sleep).
sources = [s for s in sys.argv[1].replace(",", " ").split() if s]
types = [t for t in sys.argv[2].replace(",", " ").split() if t]
for source in sources:
    for ftype in types:
        type_config = config.type_config(source, ftype) or {}
        interval = float(config.rate_limit(source, type_config).get("interval") or 0)
        print(f"{source}\t{ftype}\t{interval:g}")
PYEOF
  while IFS=$'\t' read -r _is _it _iv; do
    _iv="${_iv%$'\r'}"
    [ -n "${_iv:-}" ] || continue
    dfx::log "SLEEP ${_is}/${_it}: ${_iv}s from type interval"
  done < "$TYPE_INTERVAL_FILE"
fi
export TYPE_INTERVAL_FILE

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
fetch_run_unit() {  # <src> <ftype> <date_label> <date_args> [unit args...]
  # On SIGINT/TERM the EXIT trap may remove RESULTS_DIR while an in-flight
  # worker_run sub-job is still dispatching; bail out quietly instead of
  # emitting a cascade of "No such file or directory" errors.
  [ -d "$RESULTS_DIR" ] || return 130
  local src="$1" ftype="$2" label="$3" date_args="$4"; shift 4
  # The date dimension is either one day (--date D) or one range
  # (--start-date S --end-date E, hist). It is passed in rather than parsed
  # back out of the argv so the unit tag reads the way the path does.
  local unit_key="${src}_${ftype}_${label//[^0-9A-Za-z]/_}"
  local task_id="${src}/${ftype}@${label}"
  local prev=""
  # Every executed wrapper call is one expanded unit; its WRAPPER_RESULT (or
  # a synthetic record) lands in $src.agg, which is what the SUMMARY counts.
  local out="$RESULTS_DIR/group.${src}.${unit_key}.out"
  local extra_args=()
  [ "$OVERWRITE" -eq 1 ] && extra_args+=(--overwrite)
  [ "$CSV" -eq 1 ] && extra_args+=(--csv)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)
  # B1: hand the wrapper its already-resolved row (item units only -- a
  # cross-section unit has no plan row and resolves itself).
  local symbol_val="" plan_file="" prev_a=""
  for a in "$@"; do
    [ "$prev_a" = "--symbol" ] && symbol_val="$a"
    prev_a="$a"
  done
  [ -n "$symbol_val" ] && task_id="${task_id}@${symbol_val}"
  if [ -n "$symbol_val" ] && [ -n "${UNIT_PLAN:-}" ] && [ -s "$UNIT_PLAN" ]; then
    plan_file="$UNIT_PLAN"
    extra_args+=(--plan "$plan_file" --plan-item "$symbol_val")
  fi
  # Word splitting is intended for $date_args ("--date D" or the two range
  # flags); it is built from ISO dates, never from user text.
  # shellcheck disable=SC2086
  bash "$WRAPPER" --source "$src" --type "$ftype" --root "$ROOT" \
    "${extra_args[@]}" $date_args "$@" > "$out" 2>&1
  local rc=$?

  # Surface per-unit progress to stderr (never stdout, so --print-tasks and
  # task expansion stay pure). The wrapper already writes leveled [INFO] lines
  # into $out; forward everything except the machine-readable WRAPPER_RESULT
  # row, which is consumed below for aggregation.
  if [ -f "$out" ]; then
    grep -av '^WRAPPER_RESULT' "$out" >&2 || true
  fi

  # Append the wrapper's WRAPPER_RESULT line; a unit that crashed without
  # emitting one (signal / hard error) still surfaces as a synthetic record
  # so the aggregation sees every executed unit. (A pipe exit code is tail's,
  # so capture the grep output first instead of testing the pipeline.)
  # SUSPICIOUS-EMPTY is a log-only warning from run_fetch (0 rows can be a
  # holiday, but it is also how a wrong request looks). Surface its count in
  # the batch summary so it cannot be missed just because nobody read per-unit
  # logs -- see §15.8 of HANDOFF.
  if grep -aq 'SUSPICIOUS-EMPTY' "$out"; then
    printf '%s\t%s\n' "$src" "$task_id" >> "$RESULTS_DIR/suspicious_empty.tsv"
  fi

  local wres
  wres="$(grep -a '^WRAPPER_RESULT' "$out" | tail -1 || true)"
  if [ -n "$wres" ]; then
    printf '%s\n' "$wres" >> "$RESULTS_DIR/$src.agg"
  else
    printf 'WRAPPER_RESULT\t-\t-\t%s\n' "$task_id" >> "$RESULTS_DIR/$src.agg"
  fi

  # Rate control: --sleep is the minimum gap between actual requests, so only
  # units that really ran (5/6/8 are "not run") pay it.
  # Per-unit gap: explicit --sleep wins; otherwise this unit's own
  # (source,type) interval from the config-derived table.
  local pause="$SLEEP_SEC"
  if [ -z "$pause" ] && [ -f "$TYPE_INTERVAL_FILE" ]; then
    while IFS=$'\t' read -r ps pt pv; do
      pv="${pv%$'\r'}"
      if [ "$ps" = "$src" ] && [ "$pt" = "$ftype" ]; then
        pause="$pv"
        break
      fi
    done < "$TYPE_INTERVAL_FILE"
  fi
  # Guard against an empty pause explicitly: `${pause:-0}` is "0" (non-empty)
  # when $pause is unset, so the old test fell through to `sleep ""` and GNU
  # sleep errored with "invalid time interval". Treat empty as "no pause".
  if [ -n "${pause:-}" ] && [ "$pause" != "0" ]; then
    case "$rc" in
      5|6|8) ;;
      *) sleep "$pause" ;;
    esac
  fi

  # Cleaning is drained once per DATE (see fetch_unit_handler), not per unit:
  # a consumer start-up costs ~2.2s and a clean unit always spans the whole
  # (source, type, date), so one drain per date is both cheaper and closer to
  # the clean unit's granularity.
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

# Serve one date's symbols through ONE python process (--fetch-batch).
#
# Opt-in: the default path still runs one wrapper per symbol, and that remains
# the checkpoint authority for every exit code. This mode exists because a
# fresh process per unit re-imports pandas (~2s) and re-runs the adapter login
# (baostock ~6.5s measured); one process per date pays that once.
#
# Protocol: `darwin-fetch --fetch-batch` reads `id|type|date|symbol|start|end`
# and answers `id|exit_code|data_rel|manifest_rel|date_key|filename|elapsed_ms|
# started_at|finished_at|error`. ``date`` is empty for hist units (the range is
# the date dimension, carried by start/end). Pipe, not TAB: bash read collapses
# runs of TAB (it is IFS whitespace) and would shift every field after an empty
# one.
# Committing goes through dfx::done::commit_unit -- the same function the
# wrapper uses -- so the records are byte-identical to the default path.
#
# Echoes "<units> <failures>" for the caller's counters.
fetch_unit_handler() {  # <task_id> <task_line>
  [ -d "$RESULTS_DIR" ] || return 130
  local task_id="$1" line="$2"
  # Row: source|cat|type|date_args|item_args|exchange|loop. The loop name
  # rides the row, so item expansion never re-reads the adapter config.
  local src cat ftype date_args item_args exchange loop
  IFS='|' read -r src cat ftype date_args item_args exchange loop _source_enabled <<< "$line"

  local outer_cnt=0 date_hit inner_cnt fail_cnt item rc
  # --limit maps to the primary dimension of this row's cat: hist/meta -> items
  # per date (inner), others -> dates with work (outer). Explicit --limit-inner
  # / --limit-outer always win (old-fetch cli_resolve_limits).
  local eff_limit_inner="${LIMIT_INNER:-}" eff_limit_outer="${LIMIT_OUTER:-}"
  if [ -n "${LIMIT:-}" ] && [ -z "$eff_limit_inner" ] && [ -z "$eff_limit_outer" ]; then
    case "$cat" in
      hist|meta) eff_limit_inner="$LIMIT" ;;
      *)         eff_limit_outer="$LIMIT" ;;
    esac
  fi
  # items must be declared (and empty-initialised) before any early return:
  # set -u would otherwise make a failed expansion cascade into "unbound variable".
  local -a items=() date_specs
  local unit_date_args unit_date_label
  if [ "$cat" = "hist" ]; then
    # hist: the RANGE is the date dimension. path_dir is
    # {source}/{type}/{start_date_c}_{end_date_c} and filename is {symbol}, so
    # one unit = one symbol over the whole range. Expanding the range into
    # sessions (the old behaviour) wrote one file per day AND multiplied
    # requests by the number of sessions.
    date_specs=("$date_args")
  else
    mapfile -t date_specs < <(fetch_expand_dates "$date_args" "$ftype" "$exchange")
  fi
  # A failing auto symbol provider must NOT silently expand to an empty item
  # list: the downstream wrapper would then run one symbol-less unit and die
  # with a misleading "Unresolved template placeholder: {symbol}" instead of
  # reporting the real cache/upstream error.
  # $$ stays the parent shell's PID inside dsh::process::parallel subshells,
  # so parallel source groups would clobber each other's .items.<pid> file.
  # mktemp gives every handler invocation its own file.
  local items_tmp
  items_tmp="$(mktemp "$RESULTS_DIR/.items.XXXXXX")" || {
    dfx::log::error "SYMBOLS ${src}/${ftype}: cannot create temporary item list in $RESULTS_DIR"
    return 1
  }
  if ! dfx::batch::items "$ftype" "$item_args" "$loop" "$SYMBOLS_SPEC" > "$items_tmp"; then
    dfx::log::error "SYMBOLS ${src}/${ftype}: auto symbol resolution failed (darwin_symbols cache); pass --symbols or repair the symbol cache"
    rm -f "$items_tmp"
    # Report through the normal aggregation channel so the batch exits non-zero
    # and operators see the real cause instead of a silent total=0 success.
    if [ -d "$RESULTS_DIR" ]; then
      printf 'WRAPPER_RESULT\t1\tfail.\t%s/%s@symbol-resolve\n' "$src" "$ftype" \
        >> "$RESULTS_DIR/$src.agg"
    fi
    return 1
  fi
  mapfile -t items < "$items_tmp"
  rm -f "$items_tmp"

  local spec
  for spec in "${date_specs[@]:-}"; do
    [ -n "$spec" ] || continue
    if [ "$cat" = "hist" ]; then
      unit_date_args="$spec"
      case "$spec" in
        *--start-date*)
          local __s="${spec#*--start-date }"; __s="${__s%% *}"
          local __e="${spec##*--end-date }"; __e="${__e%% *}"
          unit_date_label="${__s}..${__e}"
          ;;
        *)
          # A hist row may pin one day (--date D); the unit label is that day
          # and the date_key is D_D, exactly like a one-day range.
          local __d="${spec#--date }"; __d="${__d%% *}"
          unit_date_label="$__d"
          ;;
      esac
    else
      unit_date_args="--date $spec"
      unit_date_label="$spec"
    fi
    # --skip-non-trading-day: an explicit --date may point at a weekend/holiday.
    # Dates that came from the calendar are trading days by construction, so
    # this only costs a check when the caller pinned dates.
    if [ "$SKIP_NON_TD" -eq 1 ] && [ -n "$DATE_SPEC" ] && [ "$cat" != "hist" ]; then
      local is_td
      dfx::batch::is_trading_day_into is_td "$spec" "$exchange"
      if [ "$is_td" != "1" ]; then
        dfx::log "SKIP-DATE $src/$ftype@$spec: not a trading day on $exchange"
        continue
      fi
    fi
    date_hit=0; inner_cnt=0; fail_cnt=0
    if [ ${#items[@]} -eq 0 ]; then
      # No inner dimension: one wrapper call per date (daily/meta/snapshot).
      fetch_run_unit "$src" "$ftype" "$unit_date_label" "$unit_date_args"
      rc=$?
      case "$rc" in
        5|6|8) : ;;                     # skip/processed/locked: not a real run
        *) date_hit=1 ;;
      esac
    else
      # B5: drop symbols whose checkpoint is already terminal so an incremental
      # run does not spawn one wrapper per finished symbol just to get exit 6.
      local -a run_items=("${items[@]}")
      if [ "$PREFILTER" -eq 1 ]; then
        mapfile -t run_items < <(
          dfx::batch::pending_items "$ROOT" "$OVERWRITE" "$src" "$ftype" \
            "$unit_date_args" "$unit_date_label" "${items[@]}"
        )
      fi
      UNIT_PLAN=""
      if [ -n "${RESULTS_DIR:-}" ] && [ -f "$(dfx::batch::plan_path "$RESULTS_DIR" "$src" "$ftype" "$unit_date_label")" ]; then
        UNIT_PLAN="$(dfx::batch::plan_path "$RESULTS_DIR" "$src" "$ftype" "$unit_date_label")"
      fi
      for item in "${run_items[@]:-}"; do
        [ -n "$item" ] || continue
        fetch_run_unit "$src" "$ftype" "$unit_date_label" "$unit_date_args" \
          "--${item_args#--}" "$item"
        rc=$?
        case "$rc" in
          5|6|8) : ;;                   # skip/processed/locked: not a real run
          *)
            inner_cnt=$((inner_cnt + 1))
            date_hit=1
            [ "$rc" -ne 0 ] && fail_cnt=$((fail_cnt + 1))
            ;;
        esac
        if [ -n "$eff_limit_inner" ] && [ "$inner_cnt" -ge "$eff_limit_inner" ]; then
          break
        fi
        # --max-failures: stop burning this date's remaining symbols once the
        # upstream looks broken (old-fetch applied it per middle).
        if [ -n "${MAX_FAILURES:-}" ] && [ "$fail_cnt" -ge "$MAX_FAILURES" ]; then
          dfx::log::warn "MAX-FAILURES ${src}/${ftype}@${unit_date_label}: ${fail_cnt} failure(s), skipping the rest"
          break
        fi
      done
    fi
    if [ "$date_hit" -gt 0 ]; then
      outer_cnt=$((outer_cnt + 1))
    fi
    # Loop rows: one completeness marker per date dimension, written only when
    # every symbol of that group reached a terminal state. slice_hist.sh gates
    # on it -- a slice built on 120 of 300 symbols looks like valid data.
    if [ "${#items[@]}" -gt 0 ] && [ "$DRY_RUN" -eq 0 ]; then
      local marker_dk
      if [ "$cat" = "hist" ]; then
        # hist writes into {start_date_c}_{end_date_c}, so a one-day hist unit
        # keys its directory D_D just like a one-day range does.
        marker_dk="${unit_date_label//../_}"
        case "$marker_dk" in
          *_*) : ;;
          *) marker_dk="${marker_dk}_${marker_dk}" ;;
        esac
      else
        marker_dk="$unit_date_label"
      fi
      marker_dk="${marker_dk//-/}"
      # The FULL item list, not the --limit-trimmed one. A limited run is a
      # shard: it stops at item N and never reaches the tail, so it must not
      # mark the group complete -- otherwise the first shard would start
      # slicing a partial market and every later stage would keep recomputing
      # on each new file (mtime-driven). Only a run that walks to the end marks.
      dfx::batch::write_complete_marker "$ROOT" "$src" "$ftype" "$marker_dk" \
        "$unit_date_label" "$RESULTS_DIR/$src.agg" "${items[@]}"
    fi

    # One drain per date covers every unit that just emitted an event; --max
    # bounds it to this date's units plus the final sweep's leftovers.
    if [ "$CLEAN" -eq 1 ] && [ "$DRY_RUN" -eq 0 ] && [ "$date_hit" -gt 0 ]; then
      bash "$CONSUMER" --queue "$DFX_EVENT_QUEUE_DIR" --root "$ROOT" \
        --max "$((inner_cnt + 1))" \
        >"$RESULTS_DIR/$src.clean.${unit_date_label//[^0-9A-Za-z]/_}.log" 2>&1 || true
    fi
    if [ -n "$eff_limit_outer" ] && [ "$outer_cnt" -ge "$eff_limit_outer" ]; then
      break
    fi
  done
}
export -f fetch_unit_handler
export WRAPPER CONSUMER ROOT RESULTS_DIR OVERWRITE CSV DRY_RUN SYMBOLS_SPEC
export LIMIT_OUTER LIMIT_INNER PREFILTER SKIP_NON_TD SLEEP_SEC MAX_FAILURES
export WORKER WORKER_DIR WORKER_MAX_UNITS WORKER_MAX_AGE WORKER_HANDLER
export DFX_WORKER_DIR DFX_WORKER_NAME

# One resident python process per source (opt-in, default on): the wrappers of
# this group then send `resolve` and `fetch` requests instead of paying a cold
# `darwin-fetch` start per unit. The wrapper still owns every checkpoint -- the
# worker only answers questions -- so a worker-less run behaves exactly as
# before, which is also the automatic fallback when this fails.
#
# Lifecycle goes through the shared dfx::worker::start_stage / stop_stage
# (scripts/lib/worker.sh), same as clean/select/derive. The only fetch-specific
# bits are the on-exit hook (SDK logout) and the global WORKER=0 downgrade so
# later source groups do not retry a worker that failed to start.
worker_start_group() {  # <src>
  [ "$WORKER" -eq 1 ] || return 0
  WORKER_DIR="${WORKER_DIR:-${DFX_WORKER_DIR:-${DFX_RUN_DIR:-$ROOT/run}/worker}}"
  if dfx::worker::start_stage "$1" "$WORKER_DIR" "$WORKER_HANDLER" \
      "$WORKER_MAX_UNITS" "$WORKER_MAX_AGE" "darwin_fetcher.worker:shutdown"; then
    dfx::log "WORKER start $1 (dir=$WORKER_DIR max_units=$WORKER_MAX_UNITS max_age=${WORKER_MAX_AGE}s)"
  else
    WORKER=0
    dfx::log::warn "WORKER start failed for $1: falling back to one process per unit"
  fi
}

run_group() {  # <source>
  local src="$1" group_file="$RESULTS_DIR/$src.tasks"
  : > "$RESULTS_DIR/$src.agg"
  awk -F'|' -v s="$src" '$1 == s' "$TASKS_FILE" > "$group_file"
  worker_start_group "$src"
  # fetch: max-parallel=1 (per-source serial). skip-codes 5(skip)/6(processed)/
  # 8(locked by a concurrent run) are not failures; no max-failures so one
  # flaky source cannot abort all.
  declare -A STATS=()
  dfx::worker::run "$group_file" fetch_unit_handler 1 STATS "5,6,8"
  local rc=$?
  dfx::worker::stop_stage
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
FAILS=0; DONE=0; EMPTY=0; SKIP=0; OTHER=0; PREFILTERED=0
SUSPECT=0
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
  # Pre-filtered (already terminal) symbols never became units, so they are
  # reported separately instead of being folded into skip=.
  s_pre=0
  [ -f "$RESULTS_DIR/$src.prefilter" ] &&
    s_pre="$(awk '{sum += $1} END {print sum + 0}' "$RESULTS_DIR/$src.prefilter")"
  PREFILTERED=$((PREFILTERED + s_pre))
  # Empty results that run_fetch flagged as suspicious (counted from the
  # machine-readable log line, not re-executed, so no extra requests).
  suspect=0
  [ -f "$RESULTS_DIR/suspicious_empty.tsv" ] &&
    suspect="$(awk -F'\t' -v s="$src" '$1 == s {n++} END {print n + 0}' "$RESULTS_DIR/suspicious_empty.tsv")"
  SUSPECT=$((SUSPECT + suspect))
  dfx::log "SUMMARY source=$src total=$((s_done + s_empty + s_skip + s_fail + s_other)) done=$s_done empty=$s_empty skip=$s_skip fail=$s_fail other=$s_other prefilter=$s_pre suspicious_empty=$suspect"
  DONE=$((DONE + s_done)); EMPTY=$((EMPTY + s_empty)); SKIP=$((SKIP + s_skip))
  FAILS=$((FAILS + s_fail)); OTHER=$((OTHER + s_other))
done

if [ "$SUSPECT" -gt 0 ]; then
  dfx::log::warn "SUSPICIOUS-EMPTY: ${SUSPECT} unit(s) returned 0 rows -- check the per-unit logs for the params (a holiday and a mistyped symbol both look like this)"
fi
dfx::stats::summary "" "$((DONE + EMPTY + SKIP + FAILS + OTHER))" \
  "$DONE" "$EMPTY" "$SKIP" "$FAILS" "$OTHER" "$CONFIG_SKIPS"
[ "$PREFILTERED" -gt 0 ] &&
  dfx::log "PREFILTER skipped=$PREFILTERED symbol(s) with a terminal checkpoint (--no-prefilter to force)"
[ "${NOTIFY:-0}" = 1 ] && dfx::notify::send_result || true
if [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log::error "FAILED UNITS: ${FAILED_UNITS[*]}"
  exit 1
fi
exit 0
