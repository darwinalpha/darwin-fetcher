#scripts/lib/batch.sh
# batch.sh - pure task expansion for the fetch orchestration tier.
#
# Contract (D24): expansion is a pure function of the filter/date options and
# the adapter matrix. dfx::batch::expand writes ONLY task records to stdout:
#   task_id|source|type|args
# It never writes a file, invokes a wrapper, or mutates state. Callers decide
# whether to capture the list (normal batch) or show it (--print-tasks), which
# makes the three-tier expansion unit-testable without network or disk.
#
# Types whose declared cli_args cannot be satisfied by either expansion shape
# (loop units carry --symbol/--start-date/--end-date; cross-section units carry
# --date) are skipped with a SKIP-TYPE warning instead of expanding into units
# that can only fail at the wrapper tier. The caller reads DFX_CONFIG_SKIPS /
# DFX_CONFIG_SKIPPED after expansion to surface the count in its summary.
#
# task_id is the same UNIT_TAG the wrapper emits in WRAPPER_RESULT:
#   source/type@YYYY-MM-DD   (cross-section)
#   source/type@SYMBOL       (loop/hist, one unit per symbol over the range)
# The '|' separator is deliberate: tab collapses empty fields under IFS.

# Prevent double-sourcing.
if [ -n "${_DFX_BATCH_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_BATCH_LOADED=1

dfx::batch::comma_has() {  # <comma-list> <item> -> 0 if list empty or contains item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  printf '%s\n' "$list" | tr ',' '\n' | grep -qFx "$item"
}

dfx::batch::comma_rejects() {  # <comma-list> <item> -> 0 if list empty or does NOT contain item
  local list="$1" item="$2"
  [ -z "$list" ] && return 0
  ! printf '%s\n' "$list" | tr ',' '\n' | grep -qFx "$item"
}

dfx::batch::region_for_type() {  # <type> -> cn|hk|us|global
  case "$1" in
    # Global index types span 13 markets, so no single region fits; the
    # ``global`` pseudo-region routes load_symbols to the compiled-in table.
    *_global_*) printf 'global' ;;
    stock_us_*|etf_us_*) printf 'us' ;;
    stock_hk_*|etf_hk_*) printf 'hk' ;;
    *) printf 'cn' ;;
  esac
}

dfx::batch::calendar_for_type() {  # <type> -> exchange name
  local ftype="$1" explicit="$2" calendar="$3"
  if [ "$explicit" -eq 1 ]; then
    printf '%s' "$calendar"
    return 0
  fi
  case "$(dfx::batch::region_for_type "$ftype")" in
    hk) printf 'HKEX' ;;
    us) printf 'NYSE' ;;
    *)  printf 'SSE' ;;
  esac
}

dfx::batch::symbol_type_for_loop() {  # <loop name> -> darwin-symbols type
  case "$1" in
    *etf*) printf 'etf' ;;
    *index*) printf 'index' ;;   # D21: index codes come from darwin-symbols
    *) printf 'stock' ;;
  esac
}

# Enumerate the full adapter matrix as "source|type|loop|enabled|cli_args".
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
        loop = cfg.get("loop", "") or ""
        cli_args = ",".join(cfg.get("cli_args") or [])
        print(f"{source}|{ftype}|{loop}|{int(enabled)}|{cli_args}")
PYEOF
}

# Which of a type's declared cli_args can batch expansion actually supply?
#   loop units carry --symbol --start-date --end-date;
#   cross-section units carry --date only.
# Prints the first unsatisfied argument (config snake_case name) or nothing
# when every declared argument is supplyable (or none are declared).
dfx::batch::unsatisfied_arg() {  # <cli_args_csv> <looped 0|1>
  local csv="$1" looped="$2" arg supplied
  [ -n "$csv" ] || return 0
  if [ "$looped" -eq 1 ]; then
    supplied=" symbol start_date end_date "
  else
    supplied=" date "
  fi
  local -a args=()
  IFS=',' read -ra args <<< "$csv"
  for arg in "${args[@]}"; do
    [ -n "$arg" ] || continue
    case "$supplied" in
      *" $arg "*) ;;
      *) printf '%s' "$arg"; return 0 ;;
    esac
  done
}

# Resolve symbol lists for loop types: auto (darwin-symbols) | FILE | LIST.
dfx::batch::load_symbols() {  # <type> <loop_name> <symbols_spec>
  local ftype="$1" loop="$2" spec="$3"
  if [ "$spec" = "auto" ]; then
    local region stype
    region="$(dfx::batch::region_for_type "$ftype")"
    stype="$(dfx::batch::symbol_type_for_loop "$loop")"
    dfx::py - "$region" "$stype" <<'PYEOF'
import contextlib
import io
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_symbols import get_static_codes, get_symbols

region, stype = sys.argv[1], sys.argv[2]
# The underlying clients announce themselves on stdout on a cold cache; that
# noise must never reach the symbol list the batch loop consumes.
sink = io.StringIO()
with contextlib.redirect_stdout(sink):
    if region == "global":
        # Global indexes span 13 markets, so the region filter cannot express
        # them. They live in the compiled-in constants as secid ``100.*``;
        # get_static_codes touches neither network nor cache.
        rows = get_static_codes(type=stype)
        rows = rows[rows["symbol"].astype(str).str.startswith("100.")]
    else:
        rows = get_symbols(region=region, type=stype)
for symbol in rows["symbol"]:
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

# Trading days for a cross-section type, formatted YYYY-MM-DD.
dfx::batch::trading_days() {  # <start> <end> <calendar>
  dfx::py - "$1" "$2" "$3" <<'PYEOF'
import sys

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_calendar import trading_days_in_range

start, end, cal = sys.argv[1], sys.argv[2], sys.argv[3]
for day in sorted(trading_days_in_range(start, end, cal)):
    print(f"{day[:4]}-{day[4:6]}-{day[6:8]}")
PYEOF
}

# Pure expansion. Reads filters/options from named arguments and writes ONLY
# "task_id|source|type|args" records to stdout. Diagnostics go to stderr.
# Usage: dfx::batch::expand <source_spec> <no_source> <types_spec> <no_types> \
#            <start> <end> <symbols_spec> <calendar> <explicit_calendar>
dfx::batch::expand() {
  local source_spec="$1" no_source="$2" types_spec="$3" no_types="$4"
  local start="$5" end="$6" symbols_spec="$7" calendar="$8" explicit="$9"
  local src ftype loop enabled cli_args sym day cal unit_tag

  # Types whose cli_args batch cannot supply are counted here so callers can
  # surface them in their SUMMARY instead of failing unit by unit at runtime.
  DFX_CONFIG_SKIPS=0
  DFX_CONFIG_SKIPPED=()

  while IFS='|' read -r src ftype loop enabled cli_args; do
    [ -n "$src" ] || continue
    dfx::batch::comma_has "$source_spec" "$src" || continue
    dfx::batch::comma_rejects "$no_source" "$src" || continue
    dfx::batch::comma_has "$types_spec" "$ftype" || continue
    dfx::batch::comma_rejects "$no_types" "$ftype" || continue
    if [ "$enabled" != "1" ]; then
      dfx::log "SKIP-TYPE $ftype: disabled"
      continue
    fi
    local looped=0 bad
    [ -n "$loop" ] && looped=1
    bad="$(dfx::batch::unsatisfied_arg "$cli_args" "$looped")"
    if [ -n "$bad" ]; then
      DFX_CONFIG_SKIPS=$((DFX_CONFIG_SKIPS + 1))
      DFX_CONFIG_SKIPPED+=("$src/$ftype")
      dfx::log::warn "SKIP-TYPE $src/$ftype: --${bad//_/-} is required but batch expansion cannot supply it; run this type via fetch_wrapper.sh with explicit args"
      continue
    fi
    if [ -n "$loop" ]; then
      local syms
      syms="$(dfx::batch::load_symbols "$ftype" "$loop" "$symbols_spec")" || return 2
      while IFS= read -r sym; do
        [ -n "$sym" ] || continue
        unit_tag="${src}/${ftype}@${sym}"
        printf '%s|%s|%s|--symbol %s --start-date %s --end-date %s\n' \
          "$unit_tag" "$src" "$ftype" "$sym" "$start" "$end"
      done <<< "$syms"
    else
      cal="$(dfx::batch::calendar_for_type "$ftype" "$explicit" "$calendar")"
      local days
      days="$(dfx::batch::trading_days "$start" "$end" "$cal")" || return 2
      while IFS= read -r day; do
        [ -n "$day" ] || continue
        unit_tag="${src}/${ftype}@${day}"
        printf '%s|%s|%s|--date %s\n' "$unit_tag" "$src" "$ftype" "$day"
      done <<< "$days"
    fi
  done < <(dfx::batch::match_types)
}
