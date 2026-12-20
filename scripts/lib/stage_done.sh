#scripts/lib/stage_done.sh
# stage_done.sh - shared checkpoint helpers for date-keyed stages (select / derive).
#
# Both select and derive store checkpoints at:
#   data/done/{stage}/{date}/{prefix}{ct}.json
# with identical freshness (input_latest_mtime == want_mtime), mutual exclusion
# clearing, and JSON record structure (differing only in `stage`).

if [ -n "${_DFX_STAGE_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_STAGE_DONE_LOADED=1

# 0 when the stage unit must NOT re-run:
#   - done./empty. present and fresh (input_latest_mtime agrees)
#   - skip. always terminal
#   - fail. never counts as processed
# $1=base $2=filename $3=want_mtime
dfx::stage_done::is_fresh() {
  local base="$1" filename="$2" want_mtime="$3" p record_mtime
  for p in "$base/done.$filename.json" "$base/empty.$filename.json" "$base/skip.$filename.json"; do
    [ -e "$p" ] || continue
    case "${p##*/}" in
      skip.*) return 0 ;;
      done.*|empty.*)
        record_mtime="$(dfx::done::record_field "$p" input_latest_mtime)"
        [ -n "$want_mtime" ] || return 1
        [ "$record_mtime" = "$want_mtime" ] || return 1
        return 0
        ;;
    esac
  done
  return 1
}

# Remove every checkpoint variant of one stage unit.
dfx::stage_done::clear() {  # <base> <filename>
  local p
  for p in "$1"/*"$2.json"; do
    [ -e "$p" ] && rm -f "$p"
  done
  return 0
}

# Write one stage checkpoint record using jq (no per-unit Python startup).
# usage: dfx::stage_done::write <stage> <base> <filename> <prefix> <unit> <date> <ct> \
#            <input_latest_mtime> <exit_code> <started_at> <finished_at> \
#            <outputs_json> <cmd_json> [rebuilt]
dfx::stage_done::write() {
  local stage="$1" base="$2" filename="$3" prefix="$4" unit="$5" date="$6" ct="$7"
  local input_mtime="$8" exit_code="${9}" started_at="${10}" finished_at="${11}"
  local outputs_json="${12}" cmd_json="${13}" rebuilt="${14:-0}"

  [ -n "$prefix" ] || return 0
  local jq; jq="$(dfx::done::jq_bin)"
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

  # Timestamp fields (D26): no per-stage manifest path here, so the wrapper's
  # UTC clock is the authoritative stamp (timezone="UTC"). Shared helper keeps
  # the field set identical to fetch/clean done records.
  local stamps
  stamps="$(dfx::done::stamp_json "" "$started_at" "$finished_at")"
  local tmp="$target.tmp.$$"
  if ! printf '%s' "$stamps" | "$jq" \
      --arg stage "$stage" --arg unit "$unit" --arg date "$date" --arg ct "$ct" \
      --arg input_mtime "$input_mtime" --arg code "$exit_code" --arg status "$status" \
      --arg raw_outputs "$outputs_json" --arg raw_cmd "$cmd_json" \
      --arg rebuilt "$rebuilt" \
      '. as $stamp |
       (($raw_outputs | fromjson? // []) | if type == "array" then . else [] end) as $outs |
       (($raw_cmd | fromjson? // []) | if type == "array" then . else [] end) as $cmd |
       {
         schema_version: "1",
         stage: $stage,
         unit: $unit,
         date: $date,
         clean_type: $ct,
         input_latest_mtime: (($input_mtime | tonumber? // 0) | floor),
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

# Sum `rows` across an outputs JSON array without starting Python.
dfx::stage_done::sum_outputs_rows() {  # <outputs_json>
  local raw="${1:-[]}" jq
  jq="$(dfx::done::jq_bin)"
  printf '%s' "$raw" | "$jq" -r \
    '(if type == "array" then [.[] | select(type == "object") | (.rows // 0 | tonumber? // 0)] | add // 0 else 0 end)' \
    2>/dev/null || printf '0'
}
