#!/usr/bin/env bash
#scripts/utils/slice_hist.sh
#
# Turn a hist range directory's {symbol}.parquet files into per-trade-date day
# files, once, as a side cache.
#
# Background:
#   clean output layout is data/clean/{clean_type}/{source}/{date_key}/
#     - daily :  {date_key}.parquet            (a single file, no slicing)
#     - single:  {symbol}.parquet x N          (date_key = YYYYMMDD)
#     - hist  :  {symbol}.parquet x N          (date_key = YYYYMMDD_YYYYMMDD)
#   The select unit is (clean_type, one trade date). If every unit read a hist
#   directory's N whole files and filtered one day out, a 36-year range would
#   roll into terabytes of I/O.
#
#   So a hist directory is scanned once into a side cache; every trade date
#   downstream then reads exactly one file:
#
#     data/clean/{ct}/{src}/{date_key}/{symbol}.parquet
#         | slice_parquet.py (duckdb, spillable)
#         v
#     data/cache/{ct}/{src}/{date_key}/{YYYYMMDD}.parquet x trade dates
#                                    + _slice.json (metadata / self-check)
#
#   The clean tree is left untouched (fetch/clean pair directories by name plus
#   timestamp to decide what to re-download).
#
# Slice conditions (all must hold):
#   1. the directory holds >= 2 *.parquet (a one-file directory is left alone:
#      reading it is already one I/O)
#   2. the directory name is a valid date_key matching --mode (hist = contains "_")
#   3. the cache directory has no _slice.json, or the src_max_mtime_ns recorded
#      there != the max mtime of the directory's *.parquet (adding or rewriting
#      one symbol affects every day's cross-section, so the whole thing is
#      recomputed)
#   --force ignores condition 3.
#
# Why "newest file mtime in the directory" rather than "directory mtime":
#   A directory mtime only means "a directory entry changed", which is not
#   sufficient for content freshness -- rewriting in place, or restoring from a
#   backup (which preserves old mtimes), leaves it untouched. A file mtime is
#   bound to content, so it is the only authority.
#   The comparison is equality, not ">=": in a restore the max mtime can go
#   *down*, and "new >= old" would miss it.
#
# Nanosecond precision and comparison:
#   find's %T@ is "seconds.fraction"; awk normalises it to a 19-character
#   string: "T" + 10-digit seconds (zero padded) + 9-digit nanoseconds
#   (right padded/truncated). The "T" prefix forces awk to compare as strings,
#   avoiding a strnum/float comparison that would drop the last digits on mawk.
#   The marker stores an integer and both sides compare "number string equality".
#
# Produced mtime semantics:
#   {YYYYMMDD}.parquet and _slice.json both get the max input mtime, so a human
#   can eyeball ages with ls. The freshness decision does not read it -- it reads
#   only the marker field.
#
# Atomicity:
#   build into {cache}.slice_tmp.$$ -> self-check passes (_slice.json exists)
#   -> move the old directory to {cache}.slice_old.$$ -> move tmp into place
#   -> delete the old directory.
#   A mid-way failure never leaves a half-built cache (trap cleanup removes
#   tmp/old).
#
# Consistency snapshot:
#   slice_parquet.py re-verifies the input directory's (file count, max
#   mtime_ns) after slicing and returns rc=4 without writing _slice.json when it
#   disagrees with what was captured before. This script retries rc=4 at most
#   twice (clean writing concurrently can collide twice in a row); still failing
#   means record the failure and do not promote.
#
# Cache metadata (_slice.json, schema_version=2):
#   src_max_mtime_ns   max input file mtime in nanoseconds -- the ONLY freshness
#                      key this script compares
#   rows_by_date       {YYYYMMDD: rows} -- the read side's contract for "was this
#                      date sliced"
#   rows_out_of_range  rows dropped by range trimming (0 when none were dropped)
#
# Range trimming (on by default; implemented in slice_parquet.py, this script
# does not participate):
#   When date_key is YYYYMMDD_YYYYMMDD (hist) or YYYYMMDD (single), only rows
#   inside that closed interval become day files. Some sources (tickflow) return
#   "the most recent N bars" instead of the interval and would otherwise spread
#   36 years of history into each range directory, producing tens of thousands of
#   out-of-range day files (8831/11806 dates seen in production). After trimming,
#   "the directory name equals its content range".
#   Disable: SLICE_KEEP_OUT_OF_RANGE=1 (the environment is inherited by the child
#   process; see the python help).
#
# Responsibility split:
#   slice_hist.sh    -- find directories, decide freshness, concurrency, atomic
#                       mv, mtime, stats
#   slice_parquet.py -- "one directory -> N day files" + range trim + row self-check
#
# Usage: scripts/utils/slice_hist.sh [options]
#
# Filters (also used by tests to pin one directory):
#   --clean-type ct1,ct2         only these clean types
#   --no-clean-type ct1,ct2      exclude these clean types (default stk_xm; see
#                                SLICE_SKIP_TYPES; an empty value clears the default)
#   --auto-skip-intraday         auto-exclude clean types whose contract output
#                                contains trade_time
#   --source src1,src2           only these sources
#   --no-source src3,src4        exclude these sources
#   --date-key dk                only this date_key (e.g. 19901219_20260731)
#   --scan DIR                   scan root (default data/clean)
#   --cache DIR                  cache root (default data/cache, mirrors clean)
#
# Modes:
#   --mode hist|single|all       which date_key kind to process (default hist)
#   --force                      ignore the staleness test, re-slice everything
#   --debug                      enable DEBUG log level
#   --dry-run                    list the directories that would be sliced
#   --limit N                    process at most N directories
#
# Completeness gate:
#   --no-require-complete        slice even when the fetch group has no
#                                _complete.json (manual backfills, fixtures)
#   --require-complete           require it (default)
#
# General:
#   --root DIR                   project root (default DFX_PROJECT_DIR)
#   --test DIR                   isolated sandbox root (full data+run isolation;
#                                mutually exclusive with --root)
#   --max-parallel N|auto        worker count (default 1; SLICE_MAX_PARALLEL
#                                overrides). auto = min(4, nproc/2): each worker
#                                is its own python process with its own
#                                memory_limit and spill directory, so N needs
#                                roughly N*1.5GB of free memory
#   --memory-limit SIZE          duckdb memory_limit (default 1GB, spillable)
#   --threads N                  duckdb threads (default 2)
#
# Exit codes:
#   0  all succeeded / 1  some failed / 2  argument error / 7  another instance
#   is already running

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
. "$SCRIPT_DIR/../lib/common.sh"
# shellcheck source=../lib/worker.sh
. "$SCRIPT_DIR/../lib/worker.sh"

SLICE_PY="$SCRIPT_DIR/slice_parquet.py"

# Scratch directory for the task list and the skip log. Deliberately a POSIX
# path rather than "${TMPDIR:-/tmp}": on MSYS/Git Bash TMPDIR is a Windows path,
# and a mixed "C:\...\Temp/foo" argument trips the host safe-delete hook as soon
# as the script removes its own scratch file (same reason worker.sh exports
# DARWIN_SH_TMPDIR=/tmp).
SLICE_SCRATCH_DIR="${SLICE_SCRATCH_DIR:-/tmp}"

_CONFIG_ROOT="$(dfx::path::native "$DFX_PROJECT_DIR")"
dfx::config::load_paths "$_CONFIG_ROOT" || true
CLEAN_BASE_DIR="${CLEAN_BASE_DIR:-${DFX_CLEAN_BASE_DIR:-data/clean}}"
CACHE_BASE_DIR="${CACHE_BASE_DIR:-${DFX_CACHE_BASE_DIR:-data/cache}}"

CLEAN_TYPE=""
SOURCE=""
NO_SOURCE=""
# Skip minute-level clean types by default: stk_xm (1m/5m/...) is not consumed
# by trade date, and slicing by day would multiply 5000x240 bars per day into
# even more files.
#   override: SLICE_SKIP_TYPES=stk_xm,stk_bidask
#   disable : SLICE_SKIP_TYPES=   (empty string, not "unset")
NO_CLEAN_TYPE="${SLICE_SKIP_TYPES-stk_xm}"
AUTO_SKIP_INTRADAY=0
DATE_KEY=""
MODE="hist"
# A hist directory is only sliceable once its fetch group is complete: the
# fetch batch drops _complete.json when the last symbol of (source, type,
# date_key) lands. Slicing a partial group yields a day file that looks valid
# but silently misses symbols -- exactly the failure mode we cannot detect
# downstream. Opt out with --no-require-complete (manual backfills, fixtures).
REQUIRE_COMPLETE=1
MAX_PARALLEL="${SLICE_MAX_PARALLEL:-1}"
MEMORY_LIMIT="${SLICE_MEMORY_LIMIT:-1GB}"
THREADS="${SLICE_THREADS:-2}"
# TTL in hours for duckdb spill directories left behind by a crash: a normal run
# deletes its own, so only a SIGKILL leaves $TMPDIR/duckdb_slice/pid<N>/.
SPILL_TTL_HOURS="${SLICE_SPILL_TTL_HOURS:-6}"
LIMIT=""
FORCE=0
DRY_RUN=0
ROOT=""
NO_REQUIRE_COMPLETE=0

# ---- stats ----
# The worker runs each handler in a subshell, so handler-side counters cannot
# reach this shell. Each handler writes one result file instead, and the summary
# aggregates after the sweep (same approach as clean_batch.sh).
SLICE_RESULTS_DIR=""

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

cpu_count() {
  local n
  n=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)
  [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] || n=1
  printf '%s\n' "$n"
}

# --max-parallel auto: min(4, nproc/2).
# Capped at 4 because each worker is a separate python/duckdb process with its
# own memory_limit and spill directory (peak ~N*1.5GB); more would not be faster
# anyway, since small-file writes and the self-check dominate.
calc_auto_parallel() {
  local n p
  n=$(cpu_count)
  p=$((n / 2))
  [ "$p" -lt 1 ] && p=1
  [ "$p" -gt 4 ] && p=4
  printf '%s\n' "$p"
}

# Declarative CLI spec via the shared dfx::cli helper -- the same template the
# *_batch scripts use: help interception, missing-value validation and
# unknown-argument rejection come from dsh::cli. Value options write straight
# into their live variables, so an absent option keeps the preset default.
dfx::cli::begin slice_hist
dfx::cli::common slice_hist limit dry-run
dfx::cli::value slice_hist clean-type --into CLEAN_TYPE --help 'Only these clean types'
dfx::cli::value slice_hist no-clean-type --into NO_CLEAN_TYPE_ARG --help 'Exclude these clean types'
dfx::cli::value slice_hist source --into SOURCE --help 'Only these sources'
dfx::cli::value slice_hist no-source --into NO_SOURCE --help 'Exclude these sources'
dfx::cli::value slice_hist date-key --into DATE_KEY --help 'Only this date_key'
dfx::cli::value slice_hist scan --into CLEAN_BASE_DIR --help 'Scan root (default data/clean)'
dfx::cli::value slice_hist cache --into CACHE_BASE_DIR --help 'Cache root (default data/cache)'
dfx::cli::value slice_hist mode --into MODE --help 'hist | single | all'
dfx::cli::value slice_hist max-parallel --into MAX_PARALLEL --help 'N or auto'
dfx::cli::value slice_hist memory-limit --into MEMORY_LIMIT --help 'duckdb memory_limit'
dfx::cli::value slice_hist threads --into THREADS --help 'duckdb threads'
dfx::cli::flag  slice_hist auto-skip-intraday --into AUTO_SKIP_INTRADAY_FLAG --help 'Auto-exclude minute-level clean types'
dfx::cli::flag  slice_hist no-require-complete --into NO_REQUIRE_COMPLETE_FLAG --help 'Slice without _complete.json'
dfx::cli::flag  slice_hist require-complete --into REQUIRE_COMPLETE_FLAG --help 'Require _complete.json (default)'
dfx::cli::flag  slice_hist force --into FORCE_FLAG --help 'Re-slice everything'
dfx::cli::finish slice_hist usage -- "$@" || exit $?

# --no-clean-type is three-state: absent keeps the SLICE_SKIP_TYPES default,
# an empty value clears it, a value appends to it (dedup happens in
# normalize_list before the scan).
if [ -n "${NO_CLEAN_TYPE_ARG+x}" ]; then
  if [ -z "$NO_CLEAN_TYPE_ARG" ]; then
    NO_CLEAN_TYPE=""
  else
    NO_CLEAN_TYPE="$NO_CLEAN_TYPE${NO_CLEAN_TYPE:+,}$NO_CLEAN_TYPE_ARG"
  fi
fi
if [ "$NO_REQUIRE_COMPLETE" -eq 1 ]; then
  REQUIRE_COMPLETE=0
fi

# Post-parse validation beyond dsh::cli's reach (ranges and enums).
# find normalises a Windows root to POSIX separators on output, so the scan and
# cache bases must use "/" for index(dir, base "/") in list_slice_dirs to match
# on Windows hosts (production containers already use POSIX paths).
CLEAN_BASE_DIR="${CLEAN_BASE_DIR//\\//}"
CACHE_BASE_DIR="${CACHE_BASE_DIR//\\//}"
CLEAN_BASE_DIR="${CLEAN_BASE_DIR%/}"
CACHE_BASE_DIR="${CACHE_BASE_DIR%/}"

if [ "$MAX_PARALLEL" = "auto" ]; then
  MAX_PARALLEL=$(calc_auto_parallel)
  dfx::log::debug "--max-parallel auto -> $MAX_PARALLEL (nproc=$(cpu_count))"
fi
if ! [[ "$MAX_PARALLEL" =~ ^[0-9]+$ ]] || [ "$MAX_PARALLEL" -lt 1 ]; then
  dfx::log::error "--max-parallel must be a positive integer or auto, got $MAX_PARALLEL"
  exit 2
fi
if ! [[ "$THREADS" =~ ^[0-9]+$ ]] || [ "$THREADS" -lt 1 ]; then
  dfx::log::error "--threads must be a positive integer, got $THREADS"
  exit 2
fi
if ! [[ "$SPILL_TTL_HOURS" =~ ^[0-9]+$ ]]; then
  dfx::log::error "SLICE_SPILL_TTL_HOURS must be a non-negative integer, got $SPILL_TTL_HOURS"
  exit 2
fi
if [ -n "$LIMIT" ] && ! [[ "$LIMIT" =~ ^[0-9]+$ ]]; then
  dfx::log::error "--limit must be a non-negative integer, got $LIMIT"
  exit 2
fi
case "$MODE" in
  hist | single | all) ;;
  *) dfx::log::error "--mode must be hist / single / all, got $MODE"; exit 2 ;;
esac

# ============================================================ intraday detection

# Comma list: trim, drop empties, deduplicate.
normalize_list() {
  local list="$1" out="" item
  local arr=()
  IFS=',' read -ra arr <<<"$list" || true
  for item in "${arr[@]:-}"; do
    item="${item//[[:space:]]/}"
    [ -n "$item" ] || continue
    case ",$out," in
      *",$item,"*) continue ;;
    esac
    out="${out:+$out,}$item"
  done
  printf '%s' "$out"
}

# A clean type whose contract output declares trade_time is "minute-level" and
# takes no part in per-day slicing.
detect_intraday_types() {
  local d="$DFX_PROJECT_DIR/src/darwin_fetcher/config/clean.d"
  [ -d "$d" ] || return 0
  grep -l '"trade_time"' "$d"/*.json 2>/dev/null |
    while IFS= read -r f; do
      local b
      b=$(basename "$f" .json)
      case "$b" in
        stk_base | stk_meta) continue ;;
      esac
      printf '%s\n' "$b"
    done | sort -u | tr '\n' ',' | sed 's/,$//'
}

# ============================================================ directory enumeration

# One find + awk pass with every filter pushed down.
# Output: "dir\tdate_key\tmax_mtime\tcount" (sorted by path).
list_slice_dirs() {
  find "$CLEAN_BASE_DIR" -mindepth 4 -maxdepth 4 -type f -name '*.parquet' \
    -printf '%h\t%f\t%T@\n' 2>/dev/null |
    awk -F'\t' \
      -v base="$CLEAN_BASE_DIR" \
      -v ct="$CLEAN_TYPE" \
      -v nct="$NO_CLEAN_TYPE" \
      -v src="$SOURCE" \
      -v nsrc="$NO_SOURCE" \
      -v dk_filter="$DATE_KEY" \
      -v mode="$MODE" '
      function in_list(v, list,   n, i, a) {
        if (list == "") return 1
        n = split(list, a, ",")
        for (i = 1; i <= n; i++) {
          gsub(/^[ \t]+|[ \t]+$/, "", a[i])
          if (a[i] == v) return 1
        }
        return 0
      }
      function is_digits(s,   i, c) {
        if (s == "") return 0
        for (i = 1; i <= length(s); i++) {
          c = substr(s, i, 1)
          if (c < "0" || c > "9") return 0
        }
        return 1
      }
      # date_key: YYYYMMDD or YYYYMMDD_YYYYMMDD.
      # No {8} interval quantifier: mawk (Ubuntu default awk) lacks ERE
      # intervals and would match nothing at all.
      function is_date_key(s,   i) {
        if (index(s, "_") == 0) return length(s) == 8 && is_digits(s)
        if (length(s) != 17 || substr(s, 9, 1) != "_") return 0
        if (!is_digits(substr(s, 1, 8))) return 0
        return is_digits(substr(s, 10))
      }
      # find -printf "%T@" -> "T" + 10-digit seconds (zero padded) + 9-digit ns.
      # The "T" prefix forces a string comparison (a 19-digit strnum would be
      # compared as a float and lose the last digits).
      function ns_of(mt,   dot, s, f) {
        dot = index(mt, ".")
        if (dot == 0) return "T" sprintf("%010d", mt) "000000000"
        s = substr(mt, 1, dot - 1)
        f = substr(mt, dot + 1)
        f = substr(f "000000000", 1, 9)
        return "T" sprintf("%010d", s) f
      }
      {
        nf++
        dir = $1
        name = $2
        mt = ns_of($3)

        if (index(dir, base "/") != 1) next
        rel = substr(dir, length(base) + 2)
        n = split(rel, p, "/")
        if (n != 3) next

        # layout: {clean_type}/{source}/{date_key}
        if (ct != "" && !in_list(p[1], ct)) next
        if (nct != "" && in_list(p[1], nct)) next
        if (src != "" && !in_list(p[2], src)) next
        if (nsrc != "" && in_list(p[2], nsrc)) next

        dk = p[3]
        if (!is_date_key(dk)) next
        if (dk_filter != "" && dk != dk_filter) next

        # hist = range (contains "_"), single = one day
        has_underscore = index(dk, "_")
        if (mode == "hist" && has_underscore == 0) next
        if (mode == "single" && has_underscore > 0) next

        stem = name
        sub(/\.parquet$/, "", stem)
        if (stem == dk) next   # already merged into one file; nothing to slice

        cnt[dir]++
        dkof[dir] = dk
        if (!(dir in newest) || mt > newest[dir]) newest[dir] = mt
      }
      END {
        if (nf == 0) {
          print "WARNING: find matched no parquet (check the directory and that find supports -printf)" > "/dev/stderr"
        }
        for (d in cnt) {
          if (cnt[d] < 2) continue        # a one-file directory is left alone
          # Column 3 is "T" + 19 chars; a string comparison preserves nanoseconds.
          printf "%s\t%s\t%s\t%d\n", d, dkof[d], newest[d], cnt[d]
        }
        if (nf > 0 && length(cnt) == 0) {
          print "WARNING: matched " nf " files but no directory meets the slicing conditions" > "/dev/stderr"
        }
      }
    ' | sort
}

# ============================================================ staleness test

# Drop candidates whose fetch group is not marked complete.
#
# One python process for the whole run (slice is a bulk step): it prints
# "incomplete<TAB>clean_type<TAB>source<TAB>date_key" for every directory whose
# producing fetch type has no _complete.json yet.
# gate_incomplete runs inside a process substitution (a subshell), so the
# skipped candidates are collected in a file rather than a variable.
gate_incomplete() {
  local line dir dk ct src key
  local -A skip=()
  # Any multi-file directory needs the gate -- hist AND single. A `single` clean
  # type is "one day, N symbol files", so merging it is the same operation as
  # slicing a hist range, just with a one-day domain (see --mode single).
  if [ "$REQUIRE_COMPLETE" -eq 1 ] && [ "$MODE" != "daily" ]; then
    local listing rc=0
    # dfx::py resolves the project interpreter (venv/bin) the same way the
    # slicer itself is launched; plain `python` may not have darwin_fetcher.
    # The script cd's into --root, so "." is the project root here.
    listing="$(dfx::py -m darwin_fetcher.share.slice_gate --root . --mode "$MODE" \
      ${CLEAN_TYPE:+--clean-type "$CLEAN_TYPE"} 2>/dev/null)" || rc=$?
    if [ "$rc" -ne 0 ]; then
      dfx::log::warn "completeness gate unavailable (rc=$rc): slicing without it"
      listing=""
    fi
    if [ -n "$listing" ]; then
      while IFS=$'\t' read -r _tag ict isrc idk; do
        [ "$_tag" = "incomplete" ] || continue
        skip["${ict}|${isrc}|${idk}"]=1
      done <<< "$listing"
    fi
  fi

  while IFS= read -r line; do
    [ -n "$line" ] || continue
    if [ "${#skip[@]}" -gt 0 ]; then
      dir="${line%%$'\t'*}"
      dk="$(printf '%s' "$line" | cut -f2)"
      # layout: <base>/<clean_type>/<source>/<date_key>
      src="$(basename "$(dirname "$dir")")"
      ct="$(basename "$(dirname "$(dirname "$dir")")")"
      if [ -n "${skip["${ct}|${src}|${dk}"]:-}" ]; then
        [ -n "${GATE_SKIP_FILE:-}" ] && printf '%s/%s/%s\n' "$ct" "$src" "$dk" >> "$GATE_SKIP_FILE"
        continue
      fi
    fi
    printf '%s\n' "$line"
  done
}

# Input : "dir\tdate_key\tT+sec+ns\tcount" (column 3 from list_slice_dirs)
# Output: the rows that need slicing (same format)
# Test  : the marker's src_max_mtime_ns == the directory's current max mtime
#         (equality means already up to date)
filter_stale_dirs() {
  local dir dk mt cnt
  while IFS=$'\t' read -r dir dk mt cnt; do
    [ -n "$dir" ] || continue

    local rel="${dir#"$CLEAN_BASE_DIR"/}"
    local ct="${rel%%/*}"
    local rest="${rel#*/}"
    local src="${rest%%/*}"
    local cache_dir="$CACHE_BASE_DIR/$ct/$src/$dk"
    local marker="$cache_dir/_slice.json"

    if [ "$FORCE" -ne 1 ] && [ -f "$marker" ]; then
      local marker_ns mt_ns
      marker_ns=$(sed -n 's/.*"src_max_mtime_ns":[[:space:]]*\([0-9][0-9]*\).*/\1/p' \
        "$marker" 2>/dev/null | head -n1)
      # Drop the "T" prefix and leading zeros (10# forces decimal, so bash does
      # not read it as octal).
      mt_ns=$((10#${mt#T}))
      if [ -n "$marker_ns" ] && [ "$marker_ns" = "$mt_ns" ]; then
        printf '%s\n' "$dir" >>"$SLICE_SKIP_FILE"
        dfx::log::debug "already up to date, skip: $cache_dir"
        continue
      fi
    fi

    printf '%s\t%s\t%s\t%s\n' "$dir" "$dk" "$mt" "$cnt"
  done
}

# ============================================================ worker handler

# Task: "dir\tdate_key\tmax_mtime\tcount"
# Job : call slice_parquet.py to write tmp -> verify -> atomic mv -> set mtime.
#
# rc=4 means "the input was added to or rewritten while slicing" (not a constant
# snapshot); retry once, then give up.

# One slicing attempt (the python side writes tmp and self-checks).
_slice_once() {
  local dir="$1" ct="$2" src="$3" dk="$4" mt="$5" tmp="$6"

  rm -rf "$tmp"
  mkdir -p "$(dirname "$tmp")"

  dfx::py "$SLICE_PY" \
    --input-dir "$dir" \
    --out-dir "$tmp" \
    --clean-type "$ct" \
    --source "$src" \
    --date-key "$dk" \
    --src-max-mtime-ns "${mt#T}" \
    --memory-limit "$MEMORY_LIMIT" \
    --threads "$THREADS" \
    >>"${DFX_LOG_FILE:-/dev/null}" 2>&1
  local rc=$?
  [ "$rc" -ne 0 ] && return "$rc"

  # Self-check: _slice.json must exist (the python side skips it when rows do not
  # balance or the snapshot moved).
  if [ ! -f "$tmp/_slice.json" ]; then
    return 1
  fi
  return 0
}

slice_worker_handler() {
  local _task_id="$1"
  local task="$2"

  local dir dk mt cnt
  IFS=$'\t' read -r dir dk mt cnt <<<"$task"
  [ -n "$dir" ] || {
    printf 'fail\t%s\n' "empty task" >"$SLICE_RESULTS_DIR/result.${_task_id}"
    return 1
  }

  local rel="${dir#"$CLEAN_BASE_DIR"/}"
  local ct="${rel%%/*}"
  local rest="${rel#*/}"
  local src="${rest%%/*}"

  local cache_dir="$CACHE_BASE_DIR/$ct/$src/$dk"
  local tmp="${cache_dir}.slice_tmp.$$"
  local old="${cache_dir}.slice_old.$$"

  # Column 3 is "T" + 10-digit seconds + 9-digit ns -> the "@sec.frac" touch wants.
  local ns="${mt#T}"
  local sec frac touch_val
  sec=$((10#${ns:0:10}))
  frac="${ns:10:9}"
  touch_val="${sec}.${frac}"

  # 1. Slice (only tmp may be written; all business logic lives in slice_parquet.py).
  #    rc=4 -> the input moved while slicing; retry (at most twice).
  #    The interpreter comes from dfx::py, which resolves the venv/console-script
  #    environment (system python has no pyarrow/duckdb).
  local rc=0 attempt=1
  while :; do
    rc=0
    _slice_once "$dir" "$ct" "$src" "$dk" "$mt" "$tmp" || rc=$?
    if [ "$rc" -eq 4 ] && [ "$attempt" -lt 2 ]; then
      dfx::log::warn "input changed while slicing, retry $((attempt + 1))/2: $dir"
      attempt=$((attempt + 1))
      continue
    fi
    break
  done

  if [ "$rc" -ne 0 ]; then
    rm -rf "$tmp"
    printf 'fail\t%s\n' "$dir" >"$SLICE_RESULTS_DIR/result.${_task_id}"
    if [ "$rc" -eq 4 ]; then
      dfx::log::error "hit concurrent writes twice (not a constant snapshot), giving up this round: $dir"
    else
      dfx::log::error "slice failed (rc=$rc): $dir"
    fi
    return "$rc"
  fi

  # 3. Unify mtime = max input mtime (touch tmp first, then swap atomically; this
  #    only helps a human read ages with ls).
  if ! find "$tmp" -maxdepth 1 -type f -name '*.parquet' -exec touch -d "@$touch_val" {} + 2>/dev/null; then
    dfx::log::warn "cannot set parquet mtime (touch -d unavailable): $cache_dir"
  fi
  if ! touch -d "@$touch_val" "$tmp/_slice.json" 2>/dev/null; then
    dfx::log::warn "cannot set _slice.json mtime: $cache_dir"
  fi

  # 4. Atomic promotion (same-directory renames).
  rm -rf "$old"
  if [ -d "$cache_dir" ]; then
    if ! mv "$cache_dir" "$old"; then
      rm -rf "$tmp"
      printf 'fail\t%s\n' "$dir" >"$SLICE_RESULTS_DIR/result.${_task_id}"
      dfx::log::error "cannot move the old cache aside: $cache_dir"
      return 1
    fi
  fi
  if ! mv "$tmp" "$cache_dir"; then
    rm -rf "$tmp"
    [ -d "$old" ] && mv "$old" "$cache_dir"
    printf 'fail\t%s\n' "$dir" >"$SLICE_RESULTS_DIR/result.${_task_id}"
    dfx::log::error "cannot move the new cache into place: $tmp -> $cache_dir"
    return 1
  fi
  rm -rf "$old"

  local n_dates
  n_dates=$(find "$cache_dir" -maxdepth 1 -type f -name '*.parquet' 2>/dev/null | wc -l)
  printf 'ok\t%s\n' "$dir" >"$SLICE_RESULTS_DIR/result.${_task_id}"
  dfx::log::info "sliced: $dir -> $n_dates dates ($cache_dir)"
  return 0
}
export -f slice_worker_handler _slice_once
export CLEAN_BASE_DIR CACHE_BASE_DIR MEMORY_LIMIT THREADS SLICE_RESULTS_DIR

# ============================================================ spill cleanup

# slice_parquet.py spills its sort into ${TMPDIR:-/tmp}/duckdb_slice/pid<N>/ and
# removes it on a normal exit; only a SIGKILL (OOM killer) leaves it behind. This
# prunes directories older than SPILL_TTL_HOURS so they cannot accumulate.
#   override: SLICE_SPILL_TTL_HOURS (default 6, 0 = never prune),
#             SLICE_TMP_DIR (default TMPDIR/duckdb_slice)
prune_spill_dirs() {
  local root="${SLICE_TMP_DIR:-${SLICE_SCRATCH_DIR}/duckdb_slice}"
  [ -d "$root" ] || return 0
  [ "${SPILL_TTL_HOURS:-6}" -gt 0 ] || return 0

  local dirs=()
  mapfile -t dirs < <(
    find "$root" -mindepth 1 -maxdepth 1 -type d -name 'pid*' \
      -mmin "+$((SPILL_TTL_HOURS * 60))" -print 2>/dev/null
  )
  [ "${#dirs[@]}" -eq 0 ] && return 0

  printf '%s\0' "${dirs[@]}" | xargs -0 -r rm -rf 2>/dev/null || true
  dfx::log::info "pruned ${#dirs[@]} stale spill directories (>${SPILL_TTL_HOURS}h, $root)"
  return 0
}

# ============================================================ summary

slice_stats_summary() {
  local skipped=0
  if [ -n "${SLICE_SKIP_FILE:-}" ] && [ -f "$SLICE_SKIP_FILE" ]; then
    skipped=$(wc -l <"$SLICE_SKIP_FILE" | tr -d ' ')
    rm -f "$SLICE_SKIP_FILE"
  fi

  local ok=0 fail=0
  local -a failed_dirs=()
  if [ -n "${SLICE_RESULTS_DIR:-}" ] && [ -d "$SLICE_RESULTS_DIR" ]; then
    local meta
    for meta in "$SLICE_RESULTS_DIR"/result.*; do
      [ -f "$meta" ] || continue
      local st dir
      IFS=$'\t' read -r st dir <"$meta"
      case "$st" in
        ok) ok=$((ok + 1)) ;;
        fail) fail=$((fail + 1)); failed_dirs+=("$dir") ;;
      esac
    done
  fi

  dfx::log::info "---------- summary ----------"
  dfx::log::info "total: $((ok + fail))"
  dfx::log::info "  ok: $ok"
  dfx::log::info "  failed: $fail"
  dfx::log::info "  already up to date, skipped: $skipped"

  if [ "${#failed_dirs[@]}" -gt 0 ]; then
    dfx::log::info "failed directories:"
    local i=0
    local t
    for t in "${failed_dirs[@]}"; do
      dfx::log::info "  - $t"
      i=$((i + 1))
      [ "$i" -ge 20 ] && {
        dfx::log::info "  ... (${#failed_dirs[@]} in total)"
        break
      }
    done
  fi

  # The trap is the only consumer; clean up after aggregating.
  if [ -n "${SLICE_RESULTS_DIR:-}" ] && [ -d "$SLICE_RESULTS_DIR" ]; then
    rm -rf "$SLICE_RESULTS_DIR"
  fi
}

# ============================================================ main

main() {
  cd "${ROOT:-$DFX_PROJECT_DIR}" || exit 2

  # Business logging: --dry-run stays stderr-only (a pure listing writes nothing).
  local log_name="slice-hist"
  if [ "$DRY_RUN" -eq 1 ]; then
    dfx::log::init --root "${ROOT:-.}" --name "$log_name" --stderr-only || true
  else
    dfx::log::init --root "${ROOT:-.}" --name "$log_name" || true
  fi

  [ -f "$SLICE_PY" ] || {
    dfx::log::error "slice_parquet.py not found: $SLICE_PY"
    exit 1
  }
  [ -d "$CLEAN_BASE_DIR" ] || {
    dfx::log::error "data directory does not exist: $CLEAN_BASE_DIR"
    exit 2
  }

  # Script lock: two slicers must not fight over the same cache.
  if dfx::slice::lock; then
    :
  else
    dfx::log::warn "another slice_hist is running, exiting"
    exit 7
  fi

  # ---- prune spill directories left by a SIGKILL (a dry run touches nothing) ----
  [ "$DRY_RUN" -eq 1 ] || prune_spill_dirs

  # ---- auto-exclude minute-level clean types ----
  if [ "$AUTO_SKIP_INTRADAY" -eq 1 ]; then
    local auto_types
    auto_types=$(detect_intraday_types)
    if [ -n "$auto_types" ]; then
      if [ -n "$NO_CLEAN_TYPE" ]; then
        NO_CLEAN_TYPE="$NO_CLEAN_TYPE,$auto_types"
      else
        NO_CLEAN_TYPE="$auto_types"
      fi
      dfx::log::debug "auto-excluded minute-level clean types: $auto_types"
    fi
  fi

  NO_CLEAN_TYPE=$(normalize_list "$NO_CLEAN_TYPE")

  dfx::log::debug "========== slice_hist start =========="
  dfx::log::debug "scan: $CLEAN_BASE_DIR -> cache: $CACHE_BASE_DIR"
  dfx::log::debug "  mode: --mode $MODE (memory_limit=$MEMORY_LIMIT threads=$THREADS)"
  [ -n "$CLEAN_TYPE" ] && dfx::log::debug "  filter: --clean-type $CLEAN_TYPE"
  [ -n "$NO_CLEAN_TYPE" ] && dfx::log::debug "  exclude: --no-clean-type $NO_CLEAN_TYPE"
  [ -n "$SOURCE" ] && dfx::log::debug "  filter: --source $SOURCE"
  [ -n "$NO_SOURCE" ] && dfx::log::debug "  exclude: --no-source $NO_SOURCE"
  [ -n "$DATE_KEY" ] && dfx::log::debug "  filter: --date-key $DATE_KEY"
  [ "$FORCE" -eq 1 ] && dfx::log::debug "  mode: --force (ignore the staleness test)"
  [ "$DRY_RUN" -eq 1 ] && dfx::log::debug "  mode: --dry-run"

  # ---- enumerate + staleness test ----
  # The staleness test runs in a subshell; skips are written to disk and brought
  # back through SLICE_SKIP_FILE.
  SLICE_SKIP_FILE="${SLICE_SCRATCH_DIR}/slice_hist.skip.$$"
  : >"$SLICE_SKIP_FILE"

  local tasks=()
  GATE_SKIP_FILE="${SLICE_SCRATCH_DIR}/slice_hist.incomplete.$$"
  : > "$GATE_SKIP_FILE"
  mapfile -t tasks < <(list_slice_dirs | filter_stale_dirs | gate_incomplete)

  local skipped=0
  skipped=$(wc -l <"$SLICE_SKIP_FILE" | tr -d ' ')

  local incomplete_n=0
  [ -f "$GATE_SKIP_FILE" ] && incomplete_n=$(wc -l < "$GATE_SKIP_FILE" | tr -d ' ')
  if [ "${incomplete_n:-0}" -gt 0 ]; then
    dfx::log::warn "skipped ${incomplete_n} directory(ies): fetch group incomplete (no _complete.json) -- ${incomplete_n} group(s) still running or with failures"
    head -n 5 "$GATE_SKIP_FILE" | while IFS= read -r item; do
      dfx::log::debug "  incomplete: ${item}"
    done
  fi

  if [ "${#tasks[@]}" -eq 0 ]; then
    dfx::log::info "nothing to slice (${skipped:-0} already up to date)"
    rm -f "$SLICE_SKIP_FILE"
    exit 0
  fi

  if [ -n "$LIMIT" ] && [ "$LIMIT" -gt 0 ] && [ "${#tasks[@]}" -gt "$LIMIT" ]; then
    dfx::log::debug "truncating by --limit: ${#tasks[@]} -> $LIMIT"
    tasks=("${tasks[@]:0:$LIMIT}")
  fi

  dfx::log::info "to slice: ${#tasks[@]} directories (${skipped:-0} already up to date)"

  # ---- dry run ----
  if [ "$DRY_RUN" -eq 1 ]; then
    local _n="${#tasks[@]}"
    local line
    if [ "$_n" -gt 20 ]; then
      dfx::log::debug "more than 20; printing the first 20 (add filters for the full list)"
      for line in "${tasks[@]:0:20}"; do
        printf '%s\n' "${line%%$'\t'*}"
      done
      dfx::log::debug "... (of $_n, $((_n - 20)) omitted)"
    else
      for line in "${tasks[@]}"; do
        printf '%s\n' "${line%%$'\t'*}"
      done
    fi
    rm -f "$SLICE_SKIP_FILE"
    exit 0
  fi

  # ---- bounded concurrency ----
  dfx::log::debug "parallelism: $MAX_PARALLEL"

  local tasks_file="${SLICE_SCRATCH_DIR}/slice_hist.tasks.$$"
  printf '%s\n' "${tasks[@]}" >"$tasks_file"

  SLICE_RESULTS_DIR="$(mktemp -d "${SLICE_SCRATCH_DIR}/slice_hist.results.XXXXXX")"
  export SLICE_RESULTS_DIR
  # The summary trap is armed only once results exist: an early exit (help,
  # validation, dry run, nothing to slice) must not print an empty summary.
  trap 'slice_stats_summary' EXIT

  declare -A STATS=()
  local worker_rc=0
  dfx::worker::run "$tasks_file" slice_worker_handler "$MAX_PARALLEL" STATS || worker_rc=$?
  rm -f "$tasks_file"

  dfx::log::debug "========== slice_hist done =========="
  return "$worker_rc"
}

# Exclusive lock for the slice run. darwin-shell's lock module returns 7 when
# another process holds it; when flock is unavailable it degrades to "no lock"
# (Git Bash) and this returns 0 so the run still proceeds.
dfx::slice::lock() {
  local rc=0
  if dfx::worker::load_dsh && command -v dsh::lock::acquire >/dev/null 2>&1; then
    dsh::use lock >/dev/null 2>&1 || true
  fi
  if declare -F dsh::lock::acquire >/dev/null 2>&1; then
    dsh::lock::acquire "slice_hist" >/dev/null 2>&1
    rc=$?
  fi
  [ "$rc" -eq 7 ] && return 1
  return 0
}

main "$@"
exit $?
