#scripts/lib/batch.sh
# batch.sh - pure task expansion for the fetch orchestration tier.
#
# Contract (D24 + §11.24): expansion is a pure function of the filter/date
# options and the adapter matrix. dfx::batch::expand writes ONLY group-level
# task records to stdout:
#   source|cat|type|date_args|item_args|exchange|loop
# It never writes a file, invokes a wrapper, or mutates state. Callers decide
# whether to capture the list (normal batch) or show it (--print-tasks), which
# makes the three-tier expansion unit-testable without network or disk.
#
# §11.24: the task list is GROUP-LEVEL, not unit-level. Dates (date_args) and
# loop items (item_args) are NOT expanded here -- each (source, cat, type) is
# one row, and the executor tier expands dates by the row's `exchange` calendar
# and items via the runtime provider at run time. This shrinks a baostock
# single-day task list from ~17.8k rows to ~10.
#
# Types whose declared cli_args cannot be supplied by the executor shapes are
# skipped with a SKIP-TYPE warning instead of expanding into rows that can
# only fail at the wrapper tier. The caller reads DFX_CONFIG_SKIPS /
# DFX_CONFIG_SKIPPED after expansion to surface the count in its summary.
#
# The '|' separator is deliberate: tab collapses empty fields under IFS.

# Prevent double-sourcing.
if [ -n "${_DFX_BATCH_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_BATCH_LOADED=1

# Enumerate all descendants of <pid...> before signalling them. Killing only
# the top-level run_group PID leaves orphan grandchildren: dsh::process::parallel
# forks a handler subshell per task, which in turn forks wrappers/consumers.
# Those orphans keep redirecting into RESULTS_DIR after the EXIT trap deletes
# it, flooding stderr with "No such file or directory".
dfx::batch::descendants_of() {
  local -a queue=("$@") children=()
  local pid stat dir content rest state ppid
  local -A seen=()
  while [ "${#queue[@]}" -gt 0 ]; do
    pid="${queue[0]}"; queue=("${queue[@]:1}")
    [ -n "$pid" ] || continue
    children=()
    if [ -d /proc/self ]; then
      for stat in /proc/[0-9]*/stat; do
        [ -r "$stat" ] || continue
        dir="${stat%/stat}"
        content="$(<"$stat")"
        rest="${content##*) }"   # after ')': "<state> <ppid> ..."
        read -r state ppid _ <<< "$rest"
        [ "$ppid" = "$pid" ] || continue
        children+=("${dir##*/}")
      done
    elif command -v ps >/dev/null 2>&1; then
      while read -r _child _ppid; do
        [ "$_ppid" = "$pid" ] && children+=("$_child")
      done < <(ps -ef | awk -v p="$pid" '$3 == p {print $2, $3}')
    fi
    for pid in "${children[@]:-}"; do
      [ -n "$pid" ] || continue
      [ -n "${seen[$pid]:-}" ] && continue
      seen["$pid"]=1
      printf '%s\n' "$pid"
      queue+=("$pid")
    done
  done
}

# Interrupt/terminate must still reach the operator (a killed cron run that
# says nothing is indistinguishable from a silent failure).
# Stop the entire background process tree BEFORE the EXIT trap removes
# RESULTS_DIR, so no surviving grandchild can write into a deleted temp dir.
dfx::batch::stop_bg() {
  local -a roots=() descendants=() pids=() unique=()
  local pid i alive=0 entry envfile
  local -A seen=() token_seen=()
  while IFS= read -r pid; do
    [ -n "$pid" ] && roots+=("$pid")
  done < <(jobs -pr)
  if [ "${#roots[@]}" -gt 0 ]; then
    # Snapshot first: once a root is killed its children are reparented and can
    # no longer be discovered by PPID.
    while IFS= read -r pid; do
      [ -n "$pid" ] && descendants+=("$pid")
    done < <(dfx::batch::descendants_of "${roots[@]}")
  fi
  pids=("${descendants[@]:-}" "${roots[@]:-}")

  # SIGINT from ^C goes to the whole foreground process group: a top-level
  # run_group shell can die BEFORE stop_bg runs, reparenting its grandchildren
  # to PID 1 so neither jobs -pr nor PPID traversal can see them. Every process
  # forked by this batch inherits DFX_BATCH_TOKEN in /proc/<pid>/environ, so
  # sweep by that marker as well (Linux/Debian containers).
  if [ -d /proc/self ] && [ -n "${DFX_BATCH_TOKEN:-}" ]; then
    for envfile in /proc/[0-9]*/environ; do
      [ -r "$envfile" ] || continue
      pid="${envfile#/proc/}"; pid="${pid%/environ}"
      [ "$pid" = "$$" ] && continue
      [ -n "${token_seen[$pid]:-}" ] && continue
      while IFS= read -r -d '' entry; do
        if [ "$entry" = "DFX_BATCH_TOKEN=$DFX_BATCH_TOKEN" ]; then
          token_seen["$pid"]=1
          pids+=("$pid")
          break
        fi
      done < "$envfile" 2>/dev/null || true
    done
  fi

  for pid in "${pids[@]:-}"; do
    [ -n "$pid" ] || continue
    [ -n "${seen[$pid]:-}" ] && continue
    seen["$pid"]=1
    unique+=("$pid")
  done
  pids=("${unique[@]:-}")
  [ "${#pids[@]}" -eq 0 ] && return 0

  for pid in "${pids[@]}"; do
    kill -TERM "$pid" 2>/dev/null || true
  done
  for i in 1 2 3; do
    alive=0
    for pid in "${pids[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then
        alive=1
        break
      fi
    done
    [ "$alive" -eq 0 ] && break
    sleep 0.1
  done
  if [ "$alive" -ne 0 ]; then
    for pid in "${pids[@]}"; do
      kill -KILL "$pid" 2>/dev/null || true
    done
  fi
  wait 2>/dev/null || true
}

# Membership tests. Pure bash on purpose: expansion asks these six times per
# adapter row, and the previous `printf | tr | grep` pipeline forked three
# processes each time (~1000 forks, ~10s for a 60-row matrix on Windows).
dfx::batch::comma_has() {  # <comma-list> <item> -> 0 if list empty or contains item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  # Fence both sides so "a" cannot match inside "ab"; the quoted parts of the
  # pattern are literal, so regex/glob characters in $item are harmless.
  case ",$list," in *",$item,"*) return 0 ;; esac
  return 1
}

dfx::batch::comma_rejects() {  # <comma-list> <item> -> 0 if list empty or does NOT contain item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  ! dfx::batch::comma_has "$list" "$item"
}

dfx::batch::region_for_type_into() {  # <var> <type> -> cn|hk|us|global
  local __var="$1"
  case "$2" in
    # Global index types span 13 markets, so no single region fits; the
    # ``global`` pseudo-region routes load_symbols to the compiled-in table.
    *_global_*) printf -v "$__var" 'global' ;;
    stock_us_*|etf_us_*) printf -v "$__var" 'us' ;;
    stock_hk_*|etf_hk_*) printf -v "$__var" 'hk' ;;
    *) printf -v "$__var" 'cn' ;;
  esac
}

dfx::batch::region_for_type() {  # <type> -> cn|hk|us|global
  local __region
  dfx::batch::region_for_type_into __region "$1"
  printf '%s' "$__region"
}

dfx::batch::calendar_for_type_into() {  # <var> <type> <explicit 0|1> <calendar>
  local __var="$1" ftype="$2" explicit="$3" calendar="$4" region
  if [ "$explicit" -eq 1 ]; then
    printf -v "$__var" '%s' "$calendar"
    return 0
  fi
  dfx::batch::region_for_type_into region "$ftype"
  case "$region" in
    hk) printf -v "$__var" 'HKEX' ;;
    us) printf -v "$__var" 'NYSE' ;;
    global)
      # Global index types span 13 markets, so no single exchange calendar
      # fits -- routing them to SSE claimed Christmas was a session while
      # NYSE/HKEX were closed and produced holiday empties. By convention
      # they only rest on Sat/Sun: expansion yields every weekday and the
      # adapters answer per underlying market (2026-12-26 decision).
      printf -v "$__var" 'WEEKEND' ;;
    *)  printf -v "$__var" 'SSE' ;;
  esac
}

dfx::batch::calendar_for_type() {  # <type> <explicit 0|1> <calendar> -> exchange name
  local __cal
  dfx::batch::calendar_for_type_into __cal "$@"
  printf '%s' "$__cal"
}

# Calendar carried in the task row: an explicit --calendar wins; otherwise the
# adapter's configured exchange is used verbatim (SSE/HKEX/NYSE are calendar
# names). Legacy multi-market aliases fall back to the type-name derivation.
dfx::batch::calendar_for_exchange_into() {  # <var> <exchange> <type> <explicit 0|1> <calendar>
  local __var="$1" exchange="$2" ftype="$3" explicit="$4" calendar="$5"
  if [ "$explicit" -eq 1 ] && [ -n "$calendar" ]; then
    printf -v "$__var" '%s' "$calendar"
    return 0
  fi
  case "$exchange" in
    ''|SZ,SH|SH|SZ) dfx::batch::calendar_for_type_into "$__var" "$ftype" 0 "" ;;
    *) printf -v "$__var" '%s' "$exchange" ;;
  esac
}

dfx::batch::calendar_for_exchange() {  # <exchange> <type> <explicit 0|1> <calendar>
  local __cal
  dfx::batch::calendar_for_exchange_into __cal "$@"
  printf '%s' "$__cal"
}

# Enumerate the full adapter matrix as
# "source|type|category|loop|enabled|cli_args|exchange|source_enabled".
# `category` (daily|hist|single|meta|snapshot) and `exchange` come from the
# config defaults (adapter.json fetch.defaults.*); match_types carries both
# through so the executor can filter by --cat and expand dates by the row's
# exchange without re-deriving either from the type name.
dfx::batch::match_types() {
  dfx::py - <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_fetcher import config

config.load_config()
for source in config.sources():
    for ftype in config.list_types(source):
        cfg = config.type_config(source, ftype) or {}
        enabled = bool(cfg.get("enabled", True))
        source_enabled = config.source_enabled(source)
        category = cfg.get("category", "") or ""
        loop = cfg.get("loop", "") or ""
        cli_args = ",".join(cfg.get("cli_args") or [])
        exchange = cfg.get("exchange", "") or ""
        print(f"{source}|{ftype}|{category}|{loop}|{int(enabled)}|{cli_args}|{exchange}|{int(source_enabled)}")
PYEOF
}

# Which of a type's declared cli_args can the executor tier supply at runtime?
#   date | start_date | end_date  -> expanded from the exchange calendar / the
#     --date list / the --start/--end range (outer);
#   symbol | index                -> provided by the runtime item provider
#     (inner) -- only valid when the type has a loop;
# Any other argument (a static enum such as zzshare's board_kind, finance_table,
# plate_type, or an item arg on a loop-less type such as board_code on a meta)
# cannot be supplied -- such types are skipped at expansion time with a
# SKIP-TYPE warning so they surface in the SUMMARY instead of failing unit by
# unit at runtime. Prints the first unsatisfied argument (config snake_case
# name) or nothing when every declared argument is supplyable (or none are
# declared).
dfx::batch::unsatisfied_arg_into() {  # <var> <cli_args_csv> <has_loop 0|1>
  local __var="$1" csv="$2" has_loop="$3" arg supplied
  printf -v "$__var" '%s' ""
  [ -n "$csv" ] || return 0
  supplied=" date start_date end_date "
  [ "$has_loop" -eq 1 ] && supplied="${supplied} symbol index "
  local -a args=()
  IFS=',' read -ra args <<< "$csv"
  for arg in "${args[@]}"; do
    [ -n "$arg" ] || continue
    case "$supplied" in
      *" $arg "*) ;;
      *) printf -v "$__var" '%s' "$arg"; return 0 ;;
    esac
  done
}

dfx::batch::unsatisfied_arg() {  # <cli_args_csv> <has_loop 0|1>
  local __bad
  dfx::batch::unsatisfied_arg_into __bad "$1" "$2"
  printf '%s' "$__bad"
}

# Resolve symbol lists for loop types: auto | FILE | LIST.
#
# The configured loop value is a darwin-handler reference (short name, handler
# ID, or module:function). resolve_symbols dispatches it with the default auto
# expansion as params and the stage environment as ctx; the handler decides
# what items to return (filter, or another universe). An empty loop uses the
# default auto handler.
dfx::batch::load_symbols() {  # <type> <loop_ref> <symbols_spec>
  local ftype="$1" loop="$2" spec="$3"
  if [ "$spec" = "auto" ]; then
    local region
    dfx::batch::region_for_type_into region "$ftype"
    dfx::py - "$region" "$loop" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_fetcher.loops import resolve_symbols

region, loop = sys.argv[1], sys.argv[2]
for symbol in resolve_symbols(loop, region):
    print(symbol)
PYEOF
  elif [ -f "$spec" ]; then
    grep -v '^\s*$' "$spec" | grep -v '^\s*#'
  elif [ -n "$spec" ]; then
    printf '%s\n' "$spec" | tr ',' '\n'
  else
    dfx::log::error "loop type requires --symbols auto|FILE|LIST"
    return 1
  fi
}

# Last trading day before today (the --end default, §11.24). The default
# calendar is SSE -- the dominant market for the CN sources; per-type
# exchange calendars still apply at execution time.
# Previous trading day of ONE calendar, as the --end default.
#
# The default used to be computed once from SSE and applied to every row, so a
# US/HK type got a range end that belonged to the Shanghai calendar: on a day
# when only one of the two markets traded (e.g. Thanksgiving), the range either
# missed a session or asked for one that had not closed yet.
#
# "Today" is the exchange-local run day, or DFX_DATEX when the caller pinned it
# (the shell wrapper pins the run day so path resolution and fetching agree).
declare -A _DFX_BATCH_LAST_DAY_CACHE=()
dfx::batch::last_trading_day_into() {  # <var> <calendar>
  # Bash expands every word of a `local` statement before assigning any of
  # them, so `key="$cal"` on the same line would capture the caller's (empty)
  # value. Assign in two steps.
  local __var="$1" cal="${2:-SSE}"
  local key="$cal"
  if [ -n "${_DFX_BATCH_LAST_DAY_CACHE[$key]+set}" ]; then
    printf -v "$__var" '%s' "${_DFX_BATCH_LAST_DAY_CACHE[$key]}"
    return 0
  fi
  local day
  day="$(dfx::py - "$cal" <<'PYEOF'
import os
import sys

sys.stdout.reconfigure(newline="\n")

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from darwin_calendar import exchange_timezone, normalize_date, previous_trading_days

cal = sys.argv[1]
pinned = os.environ.get("DFX_DATEX", "").strip()
if pinned:
    today = normalize_date(pinned)
elif cal == "WEEKEND":
    # Global types have no single exchange calendar; anchor "today" on the
    # pipeline's home market (CST) and step back over weekends only.
    today = datetime.now(timezone.utc).astimezone(
        ZoneInfo("Asia/Shanghai")
    ).date().isoformat()
else:
    today = datetime.now(timezone.utc).astimezone(exchange_timezone(cal)).date().isoformat()
if cal == "WEEKEND":
    day = date.fromisoformat(today) - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    print(day.isoformat())
else:
    days = previous_trading_days(today, 1, cal) or []
    # previous_trading_days answers in compact form; the row contract is ISO.
    print(normalize_date(days[0]) if days else "")
PYEOF
)" || return 2
  _DFX_BATCH_LAST_DAY_CACHE[$key]="$day"
  printf -v "$__var" '%s' "$day"
}

# 1 when <cal> trades on <date>. Memoised per (date, calendar): a batch with
# --skip-non-trading-day asks this once per distinct date row, not per unit.
declare -A _DFX_BATCH_TRADING_DAY_CACHE=()
dfx::batch::is_trading_day_into() {  # <var> <date> <calendar>
  local __var="$1" date="$2" cal="${3:-SSE}"
  local key="$date|$cal"
  if [ -n "${_DFX_BATCH_TRADING_DAY_CACHE[$key]+set}" ]; then
    printf -v "$__var" '%s' "${_DFX_BATCH_TRADING_DAY_CACHE[$key]}"
    return 0
  fi
  local answer
  answer="$(dfx::py - "$date" "$cal" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")

from datetime import date

from darwin_calendar import is_trading_day, normalize_date

day, cal = sys.argv[1], sys.argv[2]
if cal == "WEEKEND":
    # Global types rest only on Sat/Sun (no single exchange calendar).
    ok = date.fromisoformat(normalize_date(day)).weekday() < 5
else:
    ok = is_trading_day(normalize_date(day), cal)
print("1" if ok else "0")
PYEOF
)" || return 2
  _DFX_BATCH_TRADING_DAY_CACHE[$key]="$answer"
  printf -v "$__var" '%s' "$answer"
}

dfx::batch::last_trading_day() {  # <calendar> (default SSE)
  local day
  dfx::batch::last_trading_day_into day "${1:-SSE}"
  printf '%s' "$day"
}

# Trading days for a cross-section type, formatted YYYY-MM-DD, NEWEST FIRST
# (§11.24: limit-outer takes the latest N dates).
#
# Memoised per (start, end, calendar): the adapter matrix has ~60 rows but only
# a handful of distinct calendars, and each miss spawns a python interpreter
# that loads darwin-calendar (~2.5s). Re-computing the same range per row cost
# ~85s of a 95s expansion.
declare -A _DFX_BATCH_DAYS_CACHE=()
# cal -> the resolved range end, filled by days_prefetch when the batch has no
# explicit --end: every row then uses its own market's previous session.
declare -A _DFX_BATCH_END_CACHE=()

# Assign the day list to <var> without forking. The no-fork form matters: the
# cache lives in this shell, so a `$(...)` capture would run in a subshell and
# throw the memo away on every call.
dfx::batch::trading_days_into() {  # <var> <start> <end> <calendar>
  # NOTE: the scratch variable must not share the caller's name -- bash is
  # dynamically scoped, so `local days` here would shadow the caller's `days`
  # and printf -v would write to the local copy.
  local __var="$1" key="$2|$3|$4" __days
  if [ -n "${_DFX_BATCH_DAYS_CACHE[$key]+set}" ]; then
    printf -v "$__var" '%s' "${_DFX_BATCH_DAYS_CACHE[$key]}"
    return 0
  fi
  __days="$(dfx::py - "$2" "$3" "$4" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from datetime import date, timedelta

from darwin_calendar import normalize_date, trading_days_in_range

start, end, cal = sys.argv[1], sys.argv[2], sys.argv[3]
if cal == "WEEKEND":
    # Global types rest only on Sat/Sun (no single exchange calendar).
    # NEWEST FIRST, matching the exchange-calendar contract that --limit-outer
    # relies on.
    d = date.fromisoformat(normalize_date(end))
    first = date.fromisoformat(normalize_date(start))
    while d >= first:
        if d.weekday() < 5:
            print(d.isoformat())
        d -= timedelta(days=1)
else:
    for day in trading_days_in_range(start, end, cal):
        print(f"{day[:4]}-{day[4:6]}-{day[6:8]}")
PYEOF
)" || return 2
  _DFX_BATCH_DAYS_CACHE[$key]="$__days"
  printf -v "$__var" '%s' "$__days"
}

# Printing form (external callers / tests). Forks only on a cache miss.
dfx::batch::trading_days() {  # <start> <end> <calendar>
  local days
  dfx::batch::trading_days_into days "$1" "$2" "$3" || return 2
  printf '%s' "$days"
}

# Fill the cache for several calendars in ONE interpreter.
#
# A per-calendar call costs a full start-up (darwin-calendar + pandas, ~2.5s).
# An adapter matrix usually needs two or three calendars, so batching them
# turns the expansion's fixed cost into a single spawn.
# Usage: dfx::batch::days_prefetch <start> <end> <calendar...>
dfx::batch::days_prefetch() {
  local start="$1" end="$2"; shift 2
  [ "$#" -gt 0 ] || return 0
  local cal row_end csv out
  out="$(dfx::py - "$start" "$end" "$@" <<'PYEOF'
import os
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from darwin_calendar import exchange_timezone, normalize_date, previous_trading_days
from darwin_calendar import trading_days_in_range


def weekend_days(a, b):
    """Global types rest only on Sat/Sun; NEWEST FIRST like exchange calendars."""
    out = []
    d = date.fromisoformat(normalize_date(b))
    first = date.fromisoformat(normalize_date(a))
    while d >= first:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out


start, end, *cals = sys.argv[1:]
pinned = os.environ.get("DFX_DATEX", "").strip()
for cal in cals:
    row_end = end
    if not row_end:
        # No explicit --end: this market's own previous session, so a US row is
        # not trimmed to the Shanghai calendar (and vice versa).
        if pinned:
            today = normalize_date(pinned)
        elif cal == "WEEKEND":
            today = datetime.now(timezone.utc).astimezone(
                ZoneInfo("Asia/Shanghai")
            ).date().isoformat()
        else:
            today = datetime.now(timezone.utc).astimezone(
                exchange_timezone(cal)
            ).date().isoformat()
        if cal == "WEEKEND":
            day = date.fromisoformat(today) - timedelta(days=1)
            while day.weekday() >= 5:
                day -= timedelta(days=1)
            row_end = day.isoformat()
        else:
            days = previous_trading_days(today, 1, cal) or []
            row_end = normalize_date(days[0]) if days else today
    if cal == "WEEKEND":
        csv_days = ",".join(weekend_days(start, row_end))
    else:
        csv_days = ",".join(
            f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in trading_days_in_range(start, row_end, cal)
        )
    print(cal + "\t" + row_end + "\t" + csv_days)
PYEOF
)" || return 2
  while IFS=$'\t' read -r cal row_end csv; do
    [ -n "$cal" ] || continue
    # Store in the same newline-separated shape a cache miss produces.
    _DFX_BATCH_DAYS_CACHE["$start|$row_end|$cal"]="${csv//,/$'\n'}"
    _DFX_BATCH_END_CACHE["$cal"]="$row_end"
  done <<< "$out"
}

# The runtime item slot name (inner provider target). Always ``symbol``: the
# fetch CLI exposes one dynamic ``--symbol`` slot for every loop type, and the
# loop function already decides which universe (stock/etf/index) the values come
# from. Emitting ``--index`` here (the old behaviour, mirroring old-fetch's
# per-type arg name) produced rows the CLI rejects with "Unknown parameter",
# so index-loop types could not run through the batch at all.
dfx::batch::item_arg_for_type_into() {  # <var> <loop_name>
  local __var="$1" loop="$2"
  printf -v "$__var" '%s' ""
  [ -n "$loop" ] || return 0
  printf -v "$__var" 'symbol'
}

dfx::batch::item_arg_for_type() {  # <loop_name>
  local __item
  dfx::batch::item_arg_for_type_into __item "$1"
  printf '%s' "$__item"
}

# Completeness marker for one (source, type, date_key) fetch unit group.
#
# Why: a hist backfill writes one file per symbol, and the clean/slice step that
# follows must not run while symbols are still missing -- a slice built on 120
# of 300 symbols looks like valid data and silently under-reports the market.
# The batch is the only layer that knows the full item list, so it writes this
# marker once the last symbol of the group reached a terminal state, and
# slice_hist.sh refuses to slice a directory without it.
#
# Rule: ok == expected, where ok counts done./empty./skip. (terminal, no
# retry needed). Any fail. leaves the group unmarked -- data is genuinely
# incomplete and the next run will pick the failed symbols up.
dfx::batch::write_complete_marker() {
  # Tail watermark, not a completeness proof.
  #
  # Requiring "every symbol has a terminal record and nothing failed" sounds
  # right and is unusable in practice: delisted symbols never return rows,
  # --limit caps a group on purpose, and a couple of permanent failures would
  # block slicing forever. What we actually need to know is "did the loop get
  # to the end of the list it was asked to walk" -- a run that reached its last
  # two symbols has, to any practical standard, covered the group.
  #
  # So: if at least one of the last two items of this run's item list left any
  # record (done./empty./skip./fail. -- all mean "the unit was attempted"), the
  # group is marked complete. A later correction adds a newer file, and
  # slice_hist.sh's freshness test re-slices that directory on its own.
  #
  # Never deletes an existing marker: another shard may have written it.
  #
  # <root> <src> <ftype> <date_key> <label> <agg_file> <items...>
  local root="$1" src="$2" ftype="$3" date_key="$4" label="$5" agg="$6"
  shift 6
  local planned="$#"
  [ -n "$date_key" ] || return 0

  local base; base="$(dfx::done::base_path "$root" "$src" "$ftype" "$date_key")"
  local target="$base/_complete.json"
  [ -f "$target" ] && return 0        # already marked: nothing to add

  # Last two items of the FULL list. A --limit run is a shard and never gets
  # here (its loop stops early), which is the point: shards must not mark, or
  # the first shard would slice a partial market and force every downstream
  # stage to recompute as more files land.
  local -a tail_items=()
  local item
  for item in "$@"; do
    tail_items+=("$item")
    [ "${#tail_items[@]}" -gt 2 ] && tail_items=("${tail_items[@]:1}")
  done
  [ "${#tail_items[@]}" -gt 0 ] || return 0

  local reached="" seen
  for item in "${tail_items[@]}"; do
    # Any record for this unit counts as "attempted", whatever its verdict.
    for seen in "$base"/*"$item".json; do
      if [ -e "$seen" ]; then
        reached="$item"
        break 2
      fi
    done
  done

  if [ -z "$reached" ]; then
    dfx::log::debug "TAIL-PENDING ${src}/${ftype}@${label}: neither of the last two items of the ${planned}-item list has a record -- slice stays blocked (a --limit shard never marks)"
    return 0
  fi

  # Counts are for the log/observability only; they do not gate anything.
  local counts ok fail
  counts="$(awk -F'\t' -v pre="${src}/${ftype}@${label}" '
    $1 == "WRAPPER_RESULT" && index($4, pre) == 1 {
      p = $3
      if (p == "done." || p == "empty." || p == "skip.") ok++
      else if (p == "fail.") fail++
    }
    END { printf "%d %d", ok + 0, fail + 0 }
  ' "$agg" 2>/dev/null)"
  ok="${counts%% *}"; fail="${counts##* }"

  local jq; jq="$(dfx::done::jq_bin)"
  mkdir -p "$base" || return 0
  local tmp="$target.tmp.$$"
  "$jq" -cn \
    --arg source "$src" --arg type "$ftype" --arg date_key "$date_key" \
    --argjson planned "$planned" --argjson ok "${ok:-0}" --argjson fail "${fail:-0}" \
    --arg tail_item "$reached" --arg finished_at "$(dfx::now_iso)" \
    '{marker_version: 2, stage: "fetch", source: $source, type: $type,
      date_key: $date_key, scope: "tail", planned: $planned, ok: $ok, fail: $fail,
      tail_item: $tail_item, finished_at: $finished_at}' > "$tmp" 2>/dev/null \
    && mv -f "$tmp" "$target" \
    || { rm -f "$tmp"; return 0; }
  dfx::log::debug "COMPLETE ${src}/${ftype}@${label}: tail reached (${reached}), ok=${ok:-0} fail=${fail:-0} of ${planned} planned -- slice may start"
}

# Expand one row's inner dimension (loop items) for a (source, type) row.
# The loop function name rides the task row, so this never re-reads the adapter
# config: a config lookup per row was one more python spawn per type.
# Usage: dfx::batch::items <type> <item_args> <loop> <symbols_spec>
dfx::batch::items() {
  local ftype="$1" item_args="$2" loop="$3" spec="${4:-auto}"
  [ -n "$item_args" ] || return 0
  # A user-supplied list wins over the provider (--symbols "A,B" or a FILE).
  if [ -n "$spec" ] && [ "$spec" != "auto" ]; then
    if [ -f "$spec" ]; then
      grep -v '^\s*$' "$spec" | grep -v '^\s*#'
    else
      printf '%s\n' "$spec" | tr ',' '\n'
    fi
    return 0
  fi
  dfx::batch::load_symbols "$ftype" "$loop" auto
}

# Drop units whose done./skip. checkpoint already exists, across the WHOLE
# date × item plane in ONE batched resolve (date-level and symbol-level short-
# circuits unified). A finished unit must not start a wrapper just to answer
# exit 6 -- ~7.6s each on a cold Python process.
#
# date_key and filename are python-owned path facts, so one batched resolve
# (`--resolve-paths --units-stdin`) serves the whole plane in a single process;
# path templates are never copied into bash (HANDOFF §18). Deliberately checks
# ONLY done./skip.: empty./fail. still go to the wrapper, where the shared
# cross-day 3-attempt budget is enforced. Any resolve failure falls back to
# the full plane: losing work is not an option.
#
# stdin:  one `date<TAB>item` row per unit (item empty when the type has no
#         inner dimension; date empty when $date_spec carries a hist range).
# stdout: the surviving `date<TAB>item` rows, in input order.
# Usage: dfx::batch::pending_units <root> <overwrite 0|1> <prefilter 0|1> \
#            <source> <type> [date_spec_base]
dfx::batch::pending_units() {
  local root="$1" overwrite="$2" prefilter="$3" src="$4" ftype="$5" date_spec="${6:-}"
  local units; units="$(cat)"
  [ -n "$units" ] || return 0
  local -a rows=()
  mapfile -t rows <<< "$units"
  if [ "$overwrite" -eq 1 ] || [ "$prefilter" -eq 0 ]; then
    printf '%s\n' "${rows[@]}"
    return 0
  fi
  local out
  # $DARWIN_FETCHER_BIN / $date_spec are word lists on purpose.
  # shellcheck disable=SC2086
  if ! out="$(printf '%s\n' "${rows[@]}" | $DARWIN_FETCHER_BIN \
        --source "$src" --type "$ftype" $date_spec --root "$root" \
        --resolve-paths --units-stdin 2>/dev/null)"; then
    dfx::log::warn "PREFILTER $src/$ftype: resolve failed, keeping all ${#rows[@]} units"
    printf '%s\n' "${rows[@]}"
    return 0
  fi
  local -a out_rows=()
  mapfile -t out_rows <<< "$out"
  local row out_row out_date out_item drel mrel date_key filename rest
  local hits=0 bad=0 i
  local -a keep=()
  for ((i = 0; i < ${#rows[@]}; i++)); do
    row="${rows[$i]}"
    out_row="${out_rows[$i]:-}"
    # Pipe, not TAB: the item column may be empty and bash read collapses
    # consecutive IFS-whitespace TABs, which would shift every later field.
    IFS='|' read -r out_date out_item drel mrel date_key filename rest <<< "$out_row"
    if [ -z "$date_key" ] || [ -z "$filename" ] || \
       [ "$out_date" != "${row%%$'\t'*}" ] || [ "$out_item" != "${row#*$'\t'}" ]; then
      bad=1
      break
    fi
    local base
    base="$(dfx::done::base_path "$root" "$src" "$ftype" "$date_key")"
    if [ -e "$base/done.$filename.json" ] || [ -e "$base/skip.$filename.json" ]; then
      hits=$((hits + 1))
      continue
    fi
    keep+=("$row")
  done
  # A resolver that answered for fewer rows (or mismatched ones) would silently
  # drop work; keep the whole plane instead. Emit only after validation.
  if [ "$bad" -ne 0 ] || [ "${#out_rows[@]}" -ne "${#rows[@]}" ]; then
    dfx::log::warn "PREFILTER $src/$ftype: resolver answered for ${#out_rows[@]}/${#rows[@]} units, keeping all"
    printf '%s\n' "${rows[@]}"
    return 0
  fi
  [ "${#keep[@]}" -eq 0 ] || printf '%s\n' "${keep[@]}"
  dfx::log::debug "PREFILTER $src/$ftype total=${#rows[@]} done=$hits pending=${#keep[@]}"
  # Per-source counter file: the group handler runs in a subshell, so the
  # summary reads these back from disk instead of shell variables.
  if [ -n "${RESULTS_DIR:-}" ] && [ "$hits" -gt 0 ]; then
    printf '%s\n' "$hits" >> "$RESULTS_DIR/$src.prefilter"
  fi
}

# Pure expansion. Reads filters/options from named arguments and writes ONLY
# "source|cat|type|date_args|item_args|exchange" group-level records to stdout.
# Diagnostics go to stderr. Dates and loop items are NOT expanded here
# (§11.24): the executor expands them at run time.
# Usage: dfx::batch::expand <source_spec> <no_source> <types_spec> <no_types> \
#            <cat_spec> <no_cat> <start> <end> <calendar> <explicit_calendar> \
#            <explicit_date_spec> [range_explicit]
# <explicit_date_spec> is the raw --date argument (may be a comma list): when
# non-empty it RIDES date_args verbatim (--date D1,D2,...) instead of being
# re-derived from the range -- explicit user dates must never be passed to the
# calendar (a comma list is not a parseable date).
# <range_explicit> (0/1, default 0) marks --start-date/--end-date/--month as
# user-supplied. meta rows are current snapshots: without an explicit --date
# they always run once for today, never expanded over the exchange calendar, and
# an explicit range is rejected instead of silently downloading decades of
# snapshots.
dfx::batch::expand() {
  local source_spec="$1" no_source="$2" types_spec="$3" no_types="$4"
  local cat_spec="$5" no_cat="$6" start="$7" end="$8"
  local calendar="$9" explicit="${10}" date_spec="${11:-}"
  local range_explicit="${12:-0}"
  local src ftype category loop enabled cli_args exchange item_arg
  local date_args item_args bad
  local looped=0 cal days

  # Types whose cli_args the executor cannot supply are counted here so callers
  # can surface them in their SUMMARY instead of failing unit by unit at runtime.
  DFX_CONFIG_SKIPS=0
  DFX_CONFIG_SKIPPED=()

  # Read the matrix once so a pre-scan can batch the calendar work: every
  # non-hist row needs a day list, and doing that per row (or per calendar)
  # costs one interpreter start-up each.
  local -a __rows=()
  mapfile -t __rows < <(dfx::batch::match_types)
  if [ -z "$date_spec" ]; then
    local -A __want=()
    local __line __s __t __c __l __e __cli __ex __cal
    for __line in "${__rows[@]}"; do
      IFS='|' read -r __s __t __c __l __e __cli __ex __src_enabled <<< "$__line"
      [ "$__e" = "1" ] || continue
      [ "$__src_enabled" = "1" ] || continue
      [ "$__c" = "hist" ] && continue
      [ "$__c" = "meta" ] && continue
      dfx::batch::calendar_for_exchange_into __cal "$__ex" "$__t" "$explicit" "$calendar"
      __want["$__cal"]=1
    done
    [ "${#__want[@]}" -gt 0 ] &&
      dfx::batch::days_prefetch "$start" "$end" "${!__want[@]}"
  fi

  for __line in "${__rows[@]}"; do
    IFS='|' read -r src ftype category loop enabled cli_args exchange source_enabled <<< "$__line"
    [ -n "$src" ] || continue
    dfx::batch::comma_has "$source_spec" "$src" || continue
    dfx::batch::comma_rejects "$no_source" "$src" || continue
    dfx::batch::comma_has "$types_spec" "$ftype" || continue
    dfx::batch::comma_rejects "$no_types" "$ftype" || continue
    dfx::batch::comma_has "$cat_spec" "$category" || continue
    dfx::batch::comma_rejects "$no_cat" "$category" || continue
    if [ "$source_enabled" != "1" ]; then
      local explicit_source=0
      [ -n "$source_spec" ] && dfx::batch::comma_has "$source_spec" "$src" && explicit_source=1
      if [ "$explicit_source" -ne 1 ]; then
        dfx::log::debug "SKIP-SOURCE $src: disabled (use --source $src to activate)"
        continue
      fi
    fi
    if [ "$enabled" != "1" ]; then
      # Explicit --types opts a disabled type in (e.g. US/HK daily fetched on
      # their own cron line, or stock_hist_5m). --source is only a filter and
      # never resurrects a disabled type; a wildcard --cat run never picks
      # disabled types either. The CLI trusts this decision and no longer
      # re-checks `enabled`.
      local explicit_type=0
      # comma_has treats an empty spec as "matches all", so require a non-empty
      # spec first -- only a *named* --types counts as explicit.
      [ -n "$types_spec" ] && dfx::batch::comma_has "$types_spec" "$ftype" && explicit_type=1
      if [ "$explicit_type" -ne 1 ]; then
        dfx::log::debug "SKIP-TYPE $ftype: disabled"
        continue
      fi
      dfx::log::debug "TYPE $src/$ftype: disabled but explicitly selected via --types"
    fi
    local bad
    looped=0
    [ -n "$loop" ] && looped=1
    dfx::batch::unsatisfied_arg_into bad "$cli_args" "$looped"
    if [ -n "$bad" ]; then
      DFX_CONFIG_SKIPS=$((DFX_CONFIG_SKIPS + 1))
      DFX_CONFIG_SKIPPED+=("$src/$ftype")
      dfx::log::warn "SKIP-TYPE $src/$ftype: --${bad//_/-} is required but the executor cannot supply it; run this type via fetch_wrapper.sh with explicit args"
      continue
    fi
    # date_args: hist is a range (--start-date/--end-date, ONE outer that the
    # wrapper takes per symbol); meta is a current snapshot pinned to ONE date
    # (today by default, or an explicit --date); every other category is a date
    # list (--date D1,D2,... newest first) that the executor turns into the
    # outer loop. Dates are still NOT expanded into rows here (§11.24): the
    # whole list rides one row's date_args. An explicit --date spec (single day
    # or comma list) rides verbatim -- it was already resolved by the user and
    # must not be handed to the calendar.
    # Resolve the calendar once per row and CARRY it in the task line so the
    # executor never has to guess it from the type name (§11.24).
    dfx::batch::calendar_for_exchange_into cal "$exchange" "$ftype" "$explicit" "$calendar"
    if [ "$category" = "meta" ]; then
      if [ -n "$date_spec" ]; then
        date_args="--date $date_spec"
      elif [ "$range_explicit" -eq 1 ]; then
        dfx::log::error "meta $src/$ftype does not accept --start-date/--end-date/--month (a snapshot runs once for the current date; use --date D to pin one day)"
        return 2
      else
        dfx::dsh::use datetime >/dev/null 2>&1 || return 2
        local meta_today
        meta_today="$(dsh::datetime::today)" || return 2
        date_args="--date $meta_today"
      fi
    elif [ -n "$date_spec" ]; then
      date_args="--date $date_spec"
    elif [ "$category" = "hist" ]; then
      local row_end="${end:-${_DFX_BATCH_END_CACHE[$cal]:-}}"
      [ -n "$row_end" ] || dfx::batch::last_trading_day_into row_end "$cal"
      date_args="--start-date $start --end-date $row_end"
    else
      # No-fork capture keeps the calendar memo alive across rows.
      local row_end="${end:-${_DFX_BATCH_END_CACHE[$cal]:-}}"
      [ -n "$row_end" ] || dfx::batch::last_trading_day_into row_end "$cal"
      dfx::batch::trading_days_into days "$start" "$row_end" "$cal" || return 2
      # Pure-bash join: a `paste` per row is two more forks on a hot loop.
      date_args="--date ${days//$'\n'/,}"
    fi
    dfx::batch::item_arg_for_type_into item_arg "$loop"
    if [ -n "$item_arg" ]; then
      item_args="--${item_arg}"
    else
      item_args=""
    fi
    printf '%s|%s|%s|%s|%s|%s|%s\n' \
      "$src" "$category" "$ftype" "$date_args" "$item_args" "$cal" "$loop"
  done
}
