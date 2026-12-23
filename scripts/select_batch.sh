#!/usr/bin/env bash
#scripts/select_batch.sh
# select_batch.sh - the orchestration tier of the select stage (multi-source
# merge only; derived types are handled by derive_batch.sh).
#
# Scans the clean tree's parquet mtimes (clean_parquet_scan.py) as the "E"
# side and data/done/select (select_done_scan.py) as the "D" side, diffs
# them, and runs the stale (date, ct) units through the unified worker with
# global bounded concurrency (old-fetch semantics: --jobs is the total
# number of parallel units).
#
# Diff strategy (mirrors old-fetch select_common.sh):
#   newer (default)  E[(date, ct)].max_mtime > D[(date, ct)].input_latest_mtime
#                    -> run; D missing -> run. fail. records scan as mtime 0
#                    (always run); skip. records scan as the far-future
#                    SKIP_MTIME sentinel (never run).
#   --all            ignore D, re-select every (date, ct) matched.
#
# Filters: --clean-type / --date (comma list) / --start-date / --end-date;
# --limit truncates to the latest N dates per ct.
#
# Usage:
#   select_batch.sh [--clean-type stk_ohlcv] [--date 20261127,...]
#                   [--start-date D] [--end-date D]
#                   [--limit N] [--jobs N] [--root DIR]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   select_batch.sh --print-tasks   # print the task list and exit
#   select_batch.sh --check         # print the diff set (human) and exit
# Modes:
#   (default)       run stale units only (fresh checkpoints are skipped)
#   --all           ignore done records, re-run everything matched
#   --notify          send WeCom notification (needs WX_ROBOT_KEY)
#   --dry-run       pass through to the wrapper tier (python --check)
#
# Exit codes: 0 all units processed (done/empty/skip), 1 some failed,
# 2 argument error.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"
# shellcheck source=lib/stats.sh
. "$SCRIPT_DIR/lib/stats.sh"
# Interrupt/terminate must still reach the operator (a killed cron run that
# says nothing is indistinguishable from a silent failure).
trap 'dfx::stats::on_signal INT' INT
trap 'dfx::stats::on_signal TERM' TERM
# shellcheck source=lib/notify.sh
. "$SCRIPT_DIR/lib/notify.sh"

CLEAN_TYPES=""; DATES_SPEC=""; START_DATE=""; END_DATE=""; LIMIT=""
JOBS="${DARWIN_FETCHER_JOBS:-4}"
ROOT=""; ALL=0; DRY_RUN=0; PRINT_TASKS=0; CHECK=0; TEST_DIR=""
WORKER=1; NO_WORKER=0; NO_WORKER_FLAG=0
WORKER_MAX_UNITS="${WORKER_MAX_UNITS:-500}"
WORKER_MAX_AGE="${WORKER_MAX_AGE:-1800}"
WORKER_HANDLER="${WORKER_HANDLER:-darwin_fetcher.worker_stages:handle}"
WORKER_DIR=""

usage() {
  # Only the leading comment block is the user-facing help; inline comments
  # further down are implementation notes and must not leak into it.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

NO_EQUIV=0

dfx::cli::begin select_batch
dfx::cli::value select_batch clean-type --into CLEAN_TYPES --help 'Clean contract filter'
dfx::cli::value select_batch date --into DATES_SPEC --help 'Run dates'
dfx::cli::value select_batch start-date --into START_DATE --help 'Range start'
dfx::cli::value select_batch end-date --into END_DATE --help 'Range end'
dfx::cli::value select_batch limit --into LIMIT --help 'Unit cap'
dfx::cli::value select_batch max-cache-fails --into MAX_CACHE_FAILS --help 'Consecutive slice-cache failures before a ct is skipped (default 5)'
dfx::cli::value select_batch jobs --into JOBS --help 'Parallel source groups'
dfx::cli::value select_batch root --into ROOT --help 'Project root'
dfx::cli::value select_batch test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  select_batch no-worker --into NO_WORKER_FLAG --help 'Disable the resident python worker'
dfx::cli::value select_batch worker-handler --into WORKER_HANDLER --help 'Worker handler module:function'
dfx::cli::value select_batch worker-max-units --into WORKER_MAX_UNITS --help 'Recycle worker after N requests'
dfx::cli::value select_batch worker-max-age --into WORKER_MAX_AGE --help 'Recycle worker after S seconds'
dfx::cli::flag  select_batch all --into ALL_FLAG --help 'Reselect fresh units'
dfx::cli::flag  select_batch dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::flag  select_batch print-tasks --into PRINT_TASKS_FLAG --help 'Print task rows and exit'
dfx::cli::flag  select_batch check --into CHECK_FLAG --help 'Print diff set only'
dfx::cli::flag  select_batch notify --into NOTIFY_FLAG --help 'Send WeCom notification'
dfx::cli::flag  select_batch no-equivalence-check --into NO_EQUIV_FLAG --help 'Skip result comparison (always rewrite)'
dfx::cli::finish select_batch usage NOTIFY_FLAG NO_WORKER_FLAG ALL_FLAG DRY_RUN_FLAG PRINT_TASKS_FLAG CHECK_FLAG NO_EQUIV_FLAG -- "$@" || exit $?
[ "$NO_WORKER" = 1 ] && WORKER=0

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

# Git Bash hands /d/... paths to Windows Python, which resolves them as
# D:\d\... -- remap to the native D:/... form (same rule as done.sh).
ROOT="$(dfx::path::native "$ROOT")"
# mktemp under a Windows TMPDIR gives the host safe-delete hook an embedded
# drive prefix to choke on; force the POSIX scratch dir (same fix as
# slice_hist.sh's SLICE_SCRATCH_DIR).
export TMPDIR="${DARWIN_SH_TMPDIR:-/tmp}"
dfx::config::load_paths "$ROOT" || true
WRAPPER="$SCRIPT_DIR/select_wrapper.sh"
SLICE_HIST="$SCRIPT_DIR/utils/slice_hist.sh"
CLEAN_SCAN="$SCRIPT_DIR/utils/clean_parquet_scan.py"
DONE_SCAN="$SCRIPT_DIR/utils/select_done_scan.py"

# Business logging: --print-tasks/--check stay stderr-only so pure selection
# writes nothing to disk.
if [ "$PRINT_TASKS" -eq 1 ] || [ "$CHECK" -eq 1 ]; then
  dfx::log::init --root "$ROOT" --name select-batch --stderr-only || true
else
  dfx::log::init --root "$ROOT" --name select-batch || true
fi

[ -f "$WRAPPER" ] || { dfx::log::error "wrapper not found: $WRAPPER"; exit 2; }
[ -f "$SLICE_HIST" ] || { dfx::log::error "slice_hist.sh not found: $SLICE_HIST"; exit 2; }

FINAL_RC=0

# ---- 1. pure scan: diff clean parquet mtimes against select done ----
# One python startup per side; both scans are a pure function of the two
# trees, so --print-tasks, --check and the default run share them.
TASKS_FILE="$(mktemp)"
RESULTS_DIR="$(mktemp -d)"
E_TMP="$(mktemp)"
D_TMP="$(mktemp)"
trap 'dfx::worker::stop_stage; rm -f "$TASKS_FILE" "$E_TMP" "$D_TMP"; rm -rf "$RESULTS_DIR"' EXIT

E_TSV="$(dfx::py "$CLEAN_SCAN" --base-dir "${DFX_CLEAN_BASE_DIR:-${ROOT}/data/clean}" 2>/dev/null)" || {
  dfx::log::error "clean parquet scan failed"; exit 2; }
D_TSV="$(dfx::py "$DONE_SCAN" --base-dir "${DFX_SELECT_DONE_DIR:-${ROOT}/data/done/select}" 2>/dev/null)" || {
  dfx::log::error "select done scan failed"; exit 2; }

# Windows Python prints CRLF; strip it so the awk numeric diff stays clean.
[ -n "$E_TSV" ] && printf '%s\n' "$E_TSV" | sed 's/\r$//' > "$E_TMP" || : > "$E_TMP"
[ -n "$D_TSV" ] && printf '%s\n' "$D_TSV" | sed 's/\r$//' > "$D_TMP" || : > "$D_TMP"

# Diff in ONE awk pass with two file args (no process substitution: both sides
# already exist as stable temp files). FILENAME dispatches the done side; the
# second pass walks E and emits runnable units. NR==FNR is NOT used: when the
# D side is empty it consumes no records, so NR==FNR holds on the E side too
# and the diff would silently produce nothing. Filters and the per-ct --limit
# apply here so the task list is final.
awk -F'\t' \
  -v DFILE="$D_TMP" \
  -v CT="$CLEAN_TYPES" -v D_SPEC="$DATES_SPEC" \
  -v START="$START_DATE" -v E_END="$END_DATE" -v LIMIT="$LIMIT" -v ALL="$ALL" '
  function contains(spec, v,   n, a, i) {
    if (spec == "") return 1
    n = split(spec, a, ",")
    for (i = 1; i <= n; i++) if (a[i] == v) return 1
    return 0
  }
  function compact(v) { gsub(/-/, "", v); return v }
  function pass_date(d,   s, e) {
    if (D_SPEC != "" && !contains(D_SPEC, d)) return 0
    s = compact(START); e = compact(E_END)
    if (s != "" && d < s) return 0
    if (e != "" && d > e) return 0
    return 1
  }
  FILENAME == DFILE {
    # D side: date ct input_latest_mtime
    if (NF >= 3) D[$2 "|" $1] = $3
    next
  }
  {
    # E side: date ct max_mtime
    if (NF < 3) next
    if (!pass_date($1)) next
    if (CT != "" && !contains(CT, $2)) next
    key = $2 "|" $1
    if (ALL != 1 && (key in D) && $3 <= D[key]) next
    if (LIMIT != "" && LIMIT + 0 > 0) {
      if (count[$2] >= LIMIT + 0) next
      count[$2]++
    }
    print $1 "\t" $2 "\t" $3
  }
' "$D_TMP" "$E_TMP" > "$TASKS_FILE" || {
  dfx::log::error "diff failed"; exit 2; }

# Task list: "date\tct\tmax_mtime" (E order: date DESC, ct ASC).
UNITS=0
while IFS= read -r line; do
  [ -n "$line" ] && UNITS=$((UNITS + 1))
done < "$TASKS_FILE"

if [ "$PRINT_TASKS" -eq 1 ]; then
  cat "$TASKS_FILE"
  exit 0
fi

if [ "$CHECK" -eq 1 ]; then
  if [ "$UNITS" -eq 0 ]; then
    dfx::log "select diff set: (empty)"
  else
    dfx::log "select diff set: $UNITS (date, ct)"
    awk -F'\t' '{ printf "  %s  %s  %s\n", $1, $2, $3 }' "$TASKS_FILE"
  fi
fi

# ---- 2. Stage 0: prepare the time-slice cache for the involved cts ----
# select reads ONLY data/cache, never falls back to N symbol files (the full
# range is TB-scale IO). slice_hist.sh is a no-op scan when the cache is
# already up to date. Failure is non-fatal: units with a missing cache exit 7
# in the engine and the quarantine below skips the rest of that ct.
CTS_CSV="$(cut -f2 "$TASKS_FILE" | sort -u | paste -sd, -)"
if [ -n "$CTS_CSV" ] && [ "$CHECK" -eq 0 ]; then
  dfx::log "Stage 0: prepare slice cache for ct: $CTS_CSV"
  SLICE_RC=0
  bash "$SLICE_HIST" --clean-type "$CTS_CSV" --root "$ROOT" >>"${DFX_LOG_FILE:-/dev/null}" 2>&1 || SLICE_RC=$?
  case "$SLICE_RC" in
    0) dfx::log "Stage 0: slice cache ready" ;;
    7) dfx::log::warn "Stage 0: another slice_hist is running (rc=7); missing caches will exit 7 in select" ;;
    *) dfx::log::warn "Stage 0: slice_hist returned $SLICE_RC; missing caches will exit 7 in select" ;;
  esac
fi

# ---- 3. flat global worker: all units share one bounded pool (old-fetch) ----
# skip codes 5 (no data) / 6 (fresh at wrapper time) are not failures; no
# max-failures so one broken unit cannot abort the sweep. A ct that exits 7
# (slice cache unavailable) is quarantined: the rest of that ct's dates skip
# this batch instead of hammering the same wall one by one.
# Slice-cache failures are handled per DATE, not per clean type: a corrupt
# (source, date_key) directory says nothing about the other dates of the same ct,
# and blacklisting the whole ct turned "3 dates unsupported" into "0 dates
# processed". What still needs a guard is hammering the same wall: after
# MAX_CACHE_FAILS consecutive exit-7 units of one ct we stop that ct for the run.
# (unsliced dirs are not failures at all -- they are excluded, see selector.)
CACHE_SKIPS="$RESULTS_DIR/cache_skips.txt"    # ct	date	detail
CT_BREAKER="$RESULTS_DIR/ct_breaker.txt"      # cts stopped by the breaker
CT_CACHE_LOG="$RESULTS_DIR/ct_cache_log.txt"  # ct	ok|fails, append-only
: > "$CACHE_SKIPS"; : > "$CT_BREAKER"; : > "$CT_CACHE_LOG"
# Consecutive exit-7 units of one ct before the breaker stops that ct.
MAX_CACHE_FAILS="${MAX_CACHE_FAILS:-5}"

select_unit_handler() {  # <task_id> <task_line>
  local task_id="$1" line="$2"
  local d ct m extra_args=()
  IFS=$'\t' read -r d ct m <<< "$line"
  # The scan TSV carries Windows CRLF; strip the trailing CR from the mtime
  # field so numeric checks/jq do not depend on the jq version's leniency.
  m="${m%$'\r'}"

  if grep -qxF "$ct" "$CT_BREAKER" 2>/dev/null; then
    dfx::log::debug "SKIP ${ct}@${d}: ct stopped by the cache-failure breaker"
    return 5
  fi

  [ "$ALL" -eq 1 ]     && extra_args+=(--overwrite)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)
  [ "$NO_EQUIV" = 1 ] && extra_args+=(--no-equivalence-check)

  # Per-unit output + metadata sidecar: no shared aggregate file, so parallel
  # workers can never interleave results. The main tier aggregates after wait.
  local out="$RESULTS_DIR/unit.${task_id}.out"
  printf '%s\t%s\t%s\n' "$ct" "$d" "$m" > "$RESULTS_DIR/unit.${task_id}.meta"
  SELECT_INPUT_LATEST_MTIME="$m" \
    bash "$WRAPPER" --clean-type "$ct" --date "$d" --root "$ROOT" \
    "${extra_args[@]}" > "$out" 2>&1
  local rc=$?

  if [ "$rc" -eq 7 ]; then
    # The engine names the culprits ("... cache: <source>/<date_key> ..."), so
    # the summary can say which date_key to fix instead of which ct to blame.
    local missing=""
    missing="$(grep -a -m1 "no usable time-slice cache" "$out" 2>/dev/null \
      | sed -E 's/.*cache: //; s/ -- run .*//')"
    printf '%s\t%s\t%s\n' "$ct" "$d" "${missing:-cache broken}" >> "$CACHE_SKIPS"
    printf '%s\tfails\n' "$ct" >> "$CT_CACHE_LOG"

    # Breaker: N consecutive exit-7 of the same ct. Consecutive matters -- a few
    # scattered failures are local damage and the remaining dates are still
    # worth running; a run of them means the ct's cache as a whole is broken.
    local streak
    streak="$(awk -F'\t' -v want="$ct" '
      { if ($1 == want) { if ($2 == "fails") n++; else n = 0 } }
      END { print n + 0 }' "$CT_CACHE_LOG")"
    if [ "$streak" -ge "$MAX_CACHE_FAILS" ]; then
      printf '%s\n' "$ct" >> "$CT_BREAKER"
      dfx::log::warn "BREAKER ${ct}: ${streak} consecutive slice-cache failures -- skipping this ct's remaining dates (run scripts/utils/slice_hist.sh --clean-type $ct first)"
    else
      dfx::log::warn "CACHE-FAIL ${ct}@${d}: ${missing:-slice cache broken} -- continuing (${streak}/${MAX_CACHE_FAILS} before the breaker trips)"
    fi
  else
    # Any other verdict (done/empty/skip) resets the consecutive counter.
    [ "$rc" -ne 7 ] && printf '%s\tok\n' "$ct" >> "$CT_CACHE_LOG"
  fi
  return "$rc"
}
export -f select_unit_handler
export WRAPPER ROOT ALL DRY_RUN NO_EQUIV RESULTS_DIR CACHE_SKIPS CT_BREAKER CT_CACHE_LOG MAX_CACHE_FAILS

if [ "$CHECK" -eq 0 ]; then
if [ "$UNITS" -eq 0 ]; then
  dfx::log "select: nothing to do"
else
dfx::log "SELECT-BATCH: $UNITS units, flat jobs=$JOBS, mode=$([ "$ALL" -eq 1 ] && echo all || echo stale)"

if [ "$WORKER" -eq 1 ] && [ -z "${DARWIN_SELECT_BIN:-}" ]; then
  WORKER_DIR="${WORKER_DIR:-${DFX_WORKER_DIR:-${DFX_RUN_DIR:-$ROOT/run}/worker}}"
  if dfx::worker::start_stage "select.$$" "$WORKER_DIR" "$WORKER_HANDLER" \
      "$WORKER_MAX_UNITS" "$WORKER_MAX_AGE"; then
    dfx::log "WORKER start select.$$ (dir=$WORKER_DIR max_units=$WORKER_MAX_UNITS max_age=${WORKER_MAX_AGE}s)"
  else
    dfx::log::warn "WORKER start failed for select: falling back to one process per unit"
  fi
fi

declare -A STATS=()
dfx::worker::run "$TASKS_FILE" select_unit_handler "$JOBS" STATS "5,6"
WORKER_RC=$?
dfx::worker::stop_stage
dfx::log "WORKER total=${STATS[total]:-0} ok=${STATS[ok]:-0} skip=${STATS[skip]:-0} fail=${STATS[fail]:-0} rc=$WORKER_RC"

# ---- 4. aggregate: prefix buckets overall ----
FAILS=0; DONE=0; EMPTY=0; SKIP=0; OTHER=0
declare -a FAILED_UNITS=()

for meta in "$RESULTS_DIR"/unit.*.meta; do
  [ -f "$meta" ] || continue
  unit_ct="" unit_tag="" code="" prefix=""
  IFS=$'\t' read -r unit_ct unit_tag unit_m <<< "$(cat "$meta")"
  [ -n "$unit_ct" ] || continue
  out="${meta%.meta}.out"
  # Capture the grep output first, then parse; a unit that crashed without a
  # WRAPPER_RESULT line still counts as `other` instead of disappearing.
  wres="$(grep -a '^WRAPPER_RESULT' "$out" | tail -1 || true)"
  if [ -n "$wres" ]; then
    IFS=$'\t' read -r _wr code prefix wr_tag <<< "$wres"
    [ -n "$wr_tag" ] && [ "$wr_tag" != "-" ] && unit_tag="$wr_tag"
  fi
  case "$prefix" in
    done.) DONE=$((DONE + 1)) ;;
    empty.) EMPTY=$((EMPTY + 1)) ;;
    skip.|processed) SKIP=$((SKIP + 1)) ;;
    fail.)
      FAILS=$((FAILS + 1)); FAILED_UNITS+=("$unit_tag")
      dfx::log::error "FAIL $unit_tag"
      ;;
    *)
      OTHER=$((OTHER + 1)); FAILED_UNITS+=("$unit_tag")
      dfx::log::error "NO-RESULT $unit_tag (exit=$code)"
      ;;
  esac
done

dfx::stats::summary "(select)" "$UNITS" "$DONE" "$EMPTY" "$SKIP" "$FAILS" "$OTHER"
[ "${NOTIFY:-0}" = 1 ] && dfx::notify::send_result || true

# Slice-cache failures: one line per ct listing the affected dates, so the
# operator sees the real scope (a few dates) instead of "the whole ct failed".
if [ -s "$CACHE_SKIPS" ]; then
  awk -F'\t' '
    { dates[$1] = (dates[$1] == "" ? $2 : dates[$1] "," $2); n[$1]++ }
    END { for (ct in dates) printf "%s\t%d\t%s\n", ct, n[ct], dates[ct] }
  ' "$CACHE_SKIPS" | sort | while IFS=$'\t' read -r ct n dates; do
    shown="$(printf '%s' "$dates" | cut -d, -f1-5)"
    extra=""
    [ "$n" -gt 5 ] && extra=" (+$((n - 5)) more)"
    dfx::log::warn "CACHE-SKIPPED ${ct}: ${n} date(s) unusable -- ${shown}${extra}"
  done
  dfx::log::warn "fix: scripts/utils/slice_hist.sh --clean-type <ct> --mode all, then re-run this batch"
fi
if [ -s "$CT_BREAKER" ]; then
  dfx::log::error "BREAKER tripped for: $(sort -u "$CT_BREAKER" | paste -sd, -) (>=${MAX_CACHE_FAILS} consecutive cache failures)"
fi

if [ "$WORKER_RC" -ne 0 ] || [ "$FAILS" -gt 0 ] || [ "$OTHER" -gt 0 ]; then
  dfx::log::error "FAILED UNITS: ${FAILED_UNITS[*]}"
  FINAL_RC=1
fi
fi  # end "UNITS -eq 0 or not"
fi  # end "CHECK -eq 0 or not"

exit "$FINAL_RC"
