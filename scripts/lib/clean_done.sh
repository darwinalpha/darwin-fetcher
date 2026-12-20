#scripts/lib/clean_done.sh
# clean_done.sh - the clean-stage checkpoint contract.
#
# One clean unit = one fetch done record. The clean done tree mirrors the
# fetch done tree with the stage segment swapped (fetch -> clean):
#   data/done/clean/{source}/{type}/{date_key}/{prefix}{filename}.json
# where date_key and filename are copied from the fetch record's raw manifest
# (daily: {date_c}; hist: {start}_{end} + symbol stem), so a fetch unit and
# its clean unit share coordinates by construction.
#
# Freshness is two-tiered (mirrors old-fetch's mtime pre-filter + hash):
#   scan tier (dfx::clean::expand): stat-only `find -printf '%T@'` join —
#     a unit is stale when its clean checkpoint is missing or older than
#     the fetch done record's mtime. This is the tier that scales.
#   wrapper tier (dfx::clean::is_fresh): authoritative gate — done./empty.
#     is terminal ONLY while source_data_hash == the fetch record's
#     data_hash. Disagreement means the unit must re-clean. skip. is always
#     terminal. fail. is never terminal (always retried).
#
# Freshness is hash-only BY DESIGN: no rule fingerprint is compared. A
# contract/rule change does not by itself invalidate existing outputs --
# re-drive those units with `clean_batch.sh --all` or `--overwrite` (manual
# policy). This keeps the gate a pure string comparison: the sweep pays no
# python startup (pandas import) per unit.
# Exit 130 (interrupted) writes nothing.
#
# Field boundary (mirrors fetch, D23):
#   clean sidecar manifests (python-owned) = output facts per clean_type:
#     rows, columns, data_hash, params, timestamps.
#   clean done record (wrapper-owned) = unit snapshot: fetch_done reference,
#     source_data_hash, outputs[], cmd argv, projected facts.

# Guard against double-sourcing.
if [ -n "${_DFX_CLEAN_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_CLEAN_DONE_LOADED=1

DFX_CLEAN_DONE_DIR="${DARWIN_FETCHER_CLEAN_DONE_DIR:-${DFX_CLEAN_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/clean}}"
export DFX_CLEAN_DONE_DIR

dfx::clean::base_path() {  # <root> <source> <type> <date_key>
  printf '%s/%s/%s/%s' "$(dfx::path::join "$1" "$DFX_CLEAN_DONE_DIR")" "$2" "$3" "$4"
}

# The fetch done record this clean unit mirrors (same coordinates, fetch
# stage). Echoes the absolute path; does not check existence.
dfx::clean::fetch_done_for() {  # <root> <source> <type> <date_key> <filename>
  printf '%s/%s/%s/%s/done.%s.json' "$(dfx::path::join "$1" "$DFX_DONE_DIR")" "$2" "$3" "$4" "$5"
}

# 0 when the clean unit must NOT re-run:
#   - done./skip. present and fresh (hash agrees)
#   - empty. present and fresh
#   - fail. never counts as processed
# $1=base $2=filename $3=fetch_done_abs
dfx::clean::is_fresh() {
  local base="$1" filename="$2" fetch_done="$3" p
  local fetch_hash record_hash
  fetch_hash="$(dfx::done::record_field "$fetch_done" data_hash)"
  for p in "$base/done.$filename.json" "$base/empty.$filename.json" "$base/skip.$filename.json"; do
    [ -e "$p" ] || continue
    case "${p##*/}" in
      skip.*) return 0 ;;
      done.*|empty.*)
        record_hash="$(dfx::done::record_field "$p" source_data_hash)"
        [ -n "$fetch_hash" ] || return 1            # fetch hash unknown: never trust
        [ "$record_hash" = "$fetch_hash" ] || return 1
        return 0
        ;;
    esac
  done
  return 1
}

# Remove every checkpoint variant of one clean unit.
dfx::clean::clear() {  # <base> <filename>
  local p
  for p in "$1"/*"$2.json"; do
    [ -e "$p" ] && rm -f "$p"
  done
  return 0
}

# Pure scan/expansion (D24 analog), two-tiered for scale:
#
#   tier 1 (shell, stat-only): two `find -printf '%p\t%T@\n'` listings (fetch
#     done tree, clean done tree) joined by one awk pass. A unit is STALE when
#     it has no skip. checkpoint and its done./empty. checkpoint is missing or
#     OLDER than the fetch done record's mtime. This tier touches the whole
#     tree but never parses JSON — it is the only part that scales with the
#     full forest (hundreds of thousands of records).
#   tier 2 (python, stale candidates only): resolves each candidate's unit
#     label from its fetch record, applies the clean_type mapping filter and
#     the per-(source,type) limit. Fresh units never reach this tier, so the
#     steady-state sweep costs two finds + one awk.
#
# Tiering consequence: contract/rule changes do not bump any mtime, and the
# wrapper gate is hash-only (no fingerprint), so they are NOT detected by
# either tier — re-drive affected units with an explicit
# `clean_batch.sh --all` sweep or `--overwrite` (manual policy).
#
# usage: dfx::clean::expand <root> <all 0|1> <source_spec> <no_source> \
#            <types_spec> <no_types> <dates_spec> <clean_type> <limit>
dfx::clean::expand() {
  local root="$1" all="$2" source_spec="$3" no_source="$4"
  local types_spec="$5" no_types="$6" dates_spec="$7" clean_type="$8" limit="$9"

  local fetch_dir clean_dir
  fetch_dir="$(dfx::path::relative "$root" "${DFX_DONE_DIR:-data/done/fetch}")"
  clean_dir="$(dfx::path::relative "$root" "${DFX_CLEAN_DONE_DIR:-data/done/clean}")"
  fetch_dir="${fetch_dir%/}"
  clean_dir="${clean_dir%/}"
  [ -d "$(dfx::path::join "$root" "$fetch_dir")" ] || return 0

  local tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/dfx_clean_scan.XXXXXX")"
  local FETCH_LIST="$tmp/fetch.tsv" CLEAN_LIST="$tmp/clean.tsv" STALE_LIST="$tmp/stale.tsv"

  (
    cd "$root" || exit 1

    find "$fetch_dir" -name 'done.*.json' -printf '%p\t%T@\n' 2>/dev/null |
      LC_ALL=C sort >"$FETCH_LIST"
    if [ -d "$clean_dir" ] && [ "$all" -ne 1 ]; then
      find "$clean_dir" -name '*.json' -printf '%p\t%T@\n' 2>/dev/null |
        LC_ALL=C sort >"$CLEAN_LIST"
    else
      : >"$CLEAN_LIST"
    fi
    # awk join: clean checkpoint missing, or older than the fetch record.
    # The list path goes through the environment: gawk applies escape
    # processing to -v assignments, which corrupts Windows backslash paths.
    DFX_CLEAN_SCAN_LIST="$CLEAN_LIST" \
      awk -F'\t' \
        -v S_SPEC="$source_spec" -v NO_S="$no_source" \
        -v T_SPEC="$types_spec" -v NO_T="$no_types" \
        -v D_SPEC="$dates_spec" -v ALL="$all" \
        -v F_PREFIX="$fetch_dir" -v C_PREFIX="$clean_dir" '
        function contains(spec, v,   n, a, i) {
          if (spec == "") return 1
          n = split(spec, a, ",")
          for (i = 1; i <= n; i++) if (a[i] == v) return 1
          return 0
        }
        function rejected(spec, v,   n, a, i) {
          if (spec == "") return 0
          n = split(spec, a, ",")
          for (i = 1; i <= n; i++) if (a[i] == v) return 1
          return 0
        }
        # FILENAME (not NR==FNR): an empty clean list must not swallow the
        # fetch records into the map.
        FILENAME == ENVIRON["DFX_CLEAN_SCAN_LIST"] { clean[$1] = $2 + 0; next }
        {
          path = $1; mt = $2 + 0
          fn = path; sub(/^.*\/done\./, "", fn); sub(/\.json$/, "", fn)
          base = path; sub(/\/done\.[^\/]*$/, "", base)
          n = split(base, seg, "/")
          if (n < 6) next
          src = seg[n-2]; typ = seg[n-1]; dk = seg[n]
          if (!contains(S_SPEC, src) || rejected(NO_S, src)) next
          if (!contains(T_SPEC, typ) || rejected(NO_T, typ)) next
          if (!contains(D_SPEC, dk)) next
          if (ALL == 1) { print path; next }
          cb = base
          if (index(cb, F_PREFIX "/") == 1) {
            cb = C_PREFIX substr(cb, length(F_PREFIX) + 1)
          } else {
            sub("/done/fetch/", "/done/clean/", cb)
          }
          if ((cb "/skip." fn ".json") in clean) next          # skip. terminal
          if ((cb "/done." fn ".json") in clean && mt <= clean[cb "/done." fn ".json"]) next
          if ((cb "/empty." fn ".json") in clean && mt <= clean[cb "/empty." fn ".json"]) next
          print path
        }' "$CLEAN_LIST" "$FETCH_LIST" >"$STALE_LIST"
  ) || return 1

  # tier 2 runs from the caller's cwd so darwin_fetcher imports resolve.
  # Reads the fetch record JSON only for stale candidates.
  "$DFX_PYTHON" - "$root" "$clean_type" "$limit" "$STALE_LIST" <<'PYEOF'
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(newline="\n")  # Windows text stdout translates \n->\r\n

from darwin_fetcher import config

root, clean_type, limit = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
limit = int(limit) if limit else 0

config.load_config()

cache: dict[tuple[str, str], bool] = {}
emitted_per_key: dict[tuple[str, str], int] = {}

for line in Path(sys.argv[4]).read_text(encoding="utf-8").splitlines():
    fetch_rel = line.strip()
    if not fetch_rel:
        continue
    parts = Path(fetch_rel).parts  # data/done/fetch/{s}/{t}/{dk}/done.{fn}.json
    if len(parts) < 7:
        continue
    source, fetch_type = parts[3], parts[4]
    key = (source, fetch_type)
    if key not in cache:
        mapped = config.clean_map_for(source, fetch_type)
        cache[key] = bool(mapped) and (
            not clean_type or clean_type in mapped
        )
    if not cache[key]:
        continue
    if limit and emitted_per_key.get(key, 0) >= limit:
        continue
    if limit:
        emitted_per_key[key] = emitted_per_key.get(key, 0) + 1
    rec_name = parts[-1][len("done."):-len(".json")]
    unit = f"{source}/{fetch_type}@{rec_name}"
    try:
        record = json.loads((root / fetch_rel).read_text(encoding="utf-8"))
        unit = str(record.get("unit") or unit)
    except (OSError, ValueError):
        pass
    print(f"{unit}|{source}|{fetch_rel}")
PYEOF
  local rc=$?
  rm -rf "$tmp"
  return "$rc"
}

# Write one clean checkpoint record. Replaces any sibling variant of THIS
# unit first (mutual exclusion, same rule as fetch).
#
# usage: dfx::clean::write <base> <filename> <prefix> <unit> <source> <type> \
#            <fetch_done_rel> <fetch_manifest_rel> <source_data_hash> \
#            <exit_code> <started_at> <finished_at> \
#            <outputs_json> <cmd_json> [rebuilt] [clean_manifest_abs]
#
# rows are summed from outputs_json; status follows the prefix. The record
# projects manifest_path/date_key from the fetch raw manifest so D25's
# event builder can fill payloads without special-casing the clean stage.
# Timestamp fields (D26) come from the clean output manifest when given, else
# from the wrapper's UTC clock via dfx::done::stamp_json.
dfx::clean::write() {
  local base="$1" filename="$2" prefix="$3" unit="$4" source="$5" ftype="$6"
  local fetch_done_rel="$7" fetch_manifest_rel="$8" source_hash="$9"
  local exit_code="${10}" started_at="${11}" finished_at="${12}"
  local outputs_json="${13}" cmd_json="${14}" rebuilt="${15:-0}"
  local clean_manifest_abs="${16:-}"
  local jq; jq="$(dfx::done::jq_bin)"
  # Fallback: derive the clean manifest from the first output's parquet path.
  # The cleaner writes one manifest per output, all sharing the same run stamps.
  if [ -z "$clean_manifest_abs" ] && [ "$prefix" = "done." ]; then
    local first_out
    first_out="$(printf '%s' "$outputs_json" | "$jq" -r \
      'if type=="array" and length>0 then (.[0].path // "") else "" end' 2>/dev/null)"
    if [ -n "$first_out" ]; then
      case "$first_out" in
        /*|[A-Za-z]:[\\/]*) clean_manifest_abs="${first_out}.meta.json" ;;
        *) clean_manifest_abs="$(pwd)/${first_out}.meta.json" ;;
      esac
    fi
  fi

  [ -n "$prefix" ] || return 0
  local date_key=""
  if [ -n "$fetch_manifest_rel" ]; then
    date_key="$(basename "$(dirname "$fetch_manifest_rel")")"
    [ "$date_key" = "." ] && date_key=""
  fi
  local status="unknown"
  case "$prefix" in
    done.) status="success" ;;
    empty.) status="empty" ;;
    skip.) status="skipped" ;;
    fail.) status="failed" ;;
  esac

  local target="$base/${prefix}${filename}.json"
  mkdir -p "$base" || return 1
  local stale=""
  for stale in "$base"/*"$filename".json; do
    [ -e "$stale" ] && rm -f "$stale"
  done

  local stamps
  stamps="$(dfx::done::stamp_json "$clean_manifest_abs" "$started_at" "$finished_at")"
  local tmp="$target.tmp.$$"
  if ! printf '%s' "$stamps" | "$jq" \
      --arg unit "$unit" --arg source "$source" --arg ftype "$ftype" \
      --arg fetch_done "$fetch_done_rel" --arg manifest "$fetch_manifest_rel" \
      --arg date_key "$date_key" --arg source_hash "$source_hash" \
      --arg code "$exit_code" --arg status "$status" \
      --arg raw_outputs "$outputs_json" --arg raw_cmd "$cmd_json" \
      --arg rebuilt "$rebuilt" \
      '. as $stamp |
       (($raw_outputs | fromjson? // []) | if type == "array" then . else [] end) as $outs |
       (($raw_cmd | fromjson? // []) | if type == "array" then . else [] end) as $cmd |
       {
         schema_version: "1",
         stage: "clean",
         unit: $unit,
         source: $source,
         type: $ftype,
         fetch_done: $fetch_done,
         manifest_path: $manifest,
         date_key: $date_key,
         source_data_hash: $source_hash,
         exit_code: ($code | tonumber? // 0),
         status: $status,
         rows: ([$outs[] | select(type == "object") | (.rows // 0 | tonumber? // 0)] | add // 0),
         outputs: $outs,
         error: "",
         timezone: $stamp.timezone,
         started_at: $stamp.started_at,
         finished_at: $stamp.finished_at,
         started_at_utc: $stamp.started_at_utc,
         finished_at_utc: $stamp.finished_at_utc,
         duration_seconds: $stamp.duration_seconds,
         cmd: (if $rebuilt == "1" then [] else $cmd end),
         rebuilt: ($rebuilt == "1")
       }' > "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    return 1
  fi
  mv -f "$tmp" "$target" || { rm -f "$tmp"; return 1; }
  printf '%s\n' "$target"
}
