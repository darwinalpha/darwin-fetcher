#scripts/lib/done.sh
# done.sh - the fetch-stage checkpoint contract (done-contract.md, D19).
#
# The wrapper tier OWNS checkpoint decisions and writes. Every record is a
# pure function of (exit code, manifest): fetch facts in the done record are
# rebuilt from raw/manifest; wrapper-only fields (cmd, invocation timestamps)
# cannot be recovered from a manifest and are marked as rebuild context.
#
# Layout (storage.done_dir defaults to data/done/fetch):
#   data/done/fetch/{source}/{type}/{date_key}/{prefix}{filename}.json
# where date_key is the rendered raw path_dir's last segment
# ({date_c} for daily/single/meta, {start}_{end} for hist) and filename is
# the raw file stem. Exactly one prefix per unit, mutually exclusive:
#   done.  success with rows > 0      (exit 0)
#   empty. success with rows == 0     (exit 0)
#   skip.  permanently skipped        (exit 5)
#   fail.  retryable failure          (exit 1/2/3/4/7 and unknown)
# Exit 130 (interrupted) writes nothing. Exit 6 is resolved by the caller
# (idempotent done. backfill after verifying the manifest).
#
# Terminal-vs-retriable (D22): done./skip. are always terminal. fail. is
# always retriable. empty. is retriable on the SAME UTC day it was written
# (the twice-a-day schedule re-fetches units whose upstream data had not
# been published yet) and terminal from the next day on.

# Guard against double-sourcing.
if [ -n "${_DFX_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_DONE_LOADED=1

DFX_DONE_DIR="${DARWIN_FETCHER_DONE_DIR:-data/done/fetch}"

# Field boundary:
#   manifest (python-owned) = fetch facts only: params, rows, columns,
#     data_hash, status, exit_code, timestamps. No path, no wrapper args.
#   done record (wrapper-owned) = batch snapshot: data_path/manifest_path,
#     data_hash snapshot, cmd argv, plus projected fetch facts.
# Both files live beside their counterparts, so moving the data tree does not
# invalidate the manifest.

# Load darwin-shell's json module. Point DARWIN_SH_TOOL_JQ at the vendored
# binary when present so field reads work on a bare checkout (no system jq).
# An explicit DARWIN_SH_TOOL_JQ always wins.
dfx::done::load_json() {
  declare -F dsh::json::get >/dev/null 2>&1 && return 0
  local lib
  if [ -n "${DARWIN_SH_LIB_DIR:-}" ] && [ -f "$DARWIN_SH_LIB_DIR/bootstrap.sh" ]; then
    lib="$DARWIN_SH_LIB_DIR"
  else
    lib="${DFX_PROJECT_DIR:-.}/../darwin-shell/src/darwin_shell/share"
    [ -f "$lib/bootstrap.sh" ] || return 1
  fi
  if [ -z "${DARWIN_SH_TOOL_JQ:-}" ]; then
    local vendored="${DFX_PROJECT_DIR:-.}/tools/jq.exe"
    if [ -x "$vendored" ]; then
      export DARWIN_SH_TOOL_JQ="$vendored"
    elif [ -x "${vendored%.exe}" ]; then
      export DARWIN_SH_TOOL_JQ="${vendored%.exe}"
    fi
  fi
  export DARWIN_SH_LIB_DIR="$lib"
  # shellcheck source=/dev/null
  . "$lib/bootstrap.sh" || return 1
  dsh::use json >/dev/null 2>&1 || return 1
  declare -F dsh::json::get >/dev/null 2>&1
}

# Checkpoint coordinates for one unit. Echoes the unit directory:
#   <root>/<done_dir>/<source>/<type>/<date_key>
# The record file inside is {prefix}{filename}.json where filename is the
# raw file stem (kept separate so callers can echo the exact record name).
dfx::done::base_path() {
  # $1=root $2=source $3=type $4=date_key
  printf '%s/%s/%s/%s/%s' "$1" "$DFX_DONE_DIR" "$2" "$3" "$4"
}

# Read one field from a checkpoint record JSON (not the raw manifest).
# Echoes the raw JSON value or "".
dfx::done::record_field() {
  local record="$1" field="$2"
  [ -f "$record" ] || { printf ''; return 0; }
  dfx::done::load_json || { printf ''; return 0; }
  dsh::json::get "$record" ".${field} // empty" --default '' 2>/dev/null || printf ''
}

# 0 if a processed marker exists for the unit and must not be re-fetched:
#   - done./skip.: always terminal
#   - empty.: terminal only when written before today (UTC); today's empty
#     is retriable so the second scheduled fetch of the day re-runs it (D22)
#   - fail.: never a processed marker (always retried)
#
# Units of a hist/loop type share one date_key directory, so every operation
# must be scoped to the unit's filename — a bare directory scan would treat
# a sibling unit's checkpoint as this unit's. When $2 (filename) is omitted
# the legacy directory-wide scan applies (used by tests).
dfx::done::is_processed() {
  local base="$1" filename="${2:-}" manifest="${3:-}" p
  local patterns=()
  if [ -n "$filename" ]; then
    patterns=("$base/done.$filename.json" "$base/empty.$filename.json" "$base/skip.$filename.json")
  else
    patterns=("$base"/done.*.json "$base"/empty.*.json "$base"/skip.*.json)
  fi
  for p in "${patterns[@]}"; do
    [ -e "$p" ] || continue
    case "${p##*/}" in
      done.*)
        # A hash snapshot that disagrees with the manifest means the data
        # file was replaced after this checkpoint was written.
        if dfx::done::hash_mismatch "$p" "$manifest"; then continue; fi
        return 0
        ;;
      skip.*) return 0 ;;
      empty.*)
        if dfx::done::hash_mismatch "$p" "$manifest"; then continue; fi
        local today finished
        today="$(date -u +%Y-%m-%d)"
        finished="$(dfx::done::record_field "$p" finished_at)"
        case "$finished" in
          "$today"*) ;;      # today's empty: retriable
          *) return 0 ;;     # older empty: terminal
        esac
        ;;
    esac
  done
  return 1
}

# Number of fail.* records for one unit (wrapper retry counter input).
dfx::done::fail_count() {
  local base="$1" filename="${2:-}"
  if [ -n "$filename" ]; then
    ls "${base}" 2>/dev/null | grep -c "^fail\.$filename\.json$"
  else
    ls "${base}" 2>/dev/null | grep -c '^fail\.'
  fi
}

# Remove every checkpoint variant of one unit. With $2 (filename) only that
# unit's records are removed; without it, every record in the directory.
# Commit one fetch unit's checkpoint: a PURE function of (exit code, manifest).
#
# Extracted from fetch_wrapper.sh so the batch tier can commit units it fetched
# in --fetch-batch mode without forking the checkpoint rules (the wrapper and
# the batch must agree byte for byte on what a record looks like). Prints the
# unit's WRAPPER_RESULT line and returns its exit code.
#
# <root> <source> <type> <unit_tag> <done_base> <filename> <manifest_rel>
#   <manifest_abs> <data_rel> <exit_code> <started_at> <finished_at>
#   <cmd_json> <dry_run>
dfx::done::commit_unit() {
  local root="$1" source="$2" ftype="$3" unit_tag="$4" base="$5" filename="$6"
  local manifest_rel="$7" manifest_abs="$8" data_rel="$9" exit_code="${10}"
  local started_at="${11}" finished_at="${12}" cmd_json="${13}" dry_run="${14:-0}"
  local prefix="" rebuilt=0 rows="" status="" record_path=""

  case "$exit_code" in
    0)
      rows="$(dfx::done::manifest_field "$manifest_abs" rows)"
      prefix="$(dfx::done::prefix_for_exit 0 "$rows")"
      ;;
    6)
      # Parquet existed from an earlier run: idempotent backfill. Only mark
      # done. when the manifest proves a successful write.
      status="$(dfx::done::manifest_field "$manifest_abs" status)"
      if [ "$status" = "success" ] || [ "$status" = "empty" ]; then
        rows="$(dfx::done::manifest_field "$manifest_abs" rows)"
        prefix="$(dfx::done::prefix_for_exit 0 "$rows")"
        dfx::log "BACKFILL ${unit_tag}: manifest verified, writing ${prefix}"
        # The original batch invocation is unknowable from raw/manifest; mark
        # this as a rebuild instead of attributing a stale cmd to the unit.
        rebuilt=1
        cmd_json="[]"
        exit_code=0
      else
        dfx::log::warn "${unit_tag}: exit 6 without a success manifest"
      fi
      ;;
    5) prefix="skip." ;;
    130) prefix="" ;;              # interrupted: no record
    *) prefix="fail." ;;
  esac

  if [ -n "$prefix" ] && [ "$dry_run" -eq 0 ]; then
    record_path="$(dfx::done::write "$base" "$filename" "$prefix" "fetch" \
      "$source" "$ftype" "$manifest_rel" "$manifest_abs" "$exit_code" \
      "$started_at" "$finished_at" "$cmd_json" "$data_rel" "$rebuilt")"
    dfx::log "DONE ${unit_tag}: ${prefix}"

    # D25: fire-and-forget only on done. (normal 0 or exit-6 backfill).
    # empty./fail./skip. and 130 never reach here; a disabled queue is a no-op.
    if [ "$prefix" = "done." ] && [ -n "$record_path" ]; then
      if [ "$rebuilt" -eq 1 ]; then
        dfx::event::emit_done "$unit_tag" "backfill" "$record_path" \
          "$manifest_abs" "$finished_at"
      else
        dfx::event::emit_done "$unit_tag" "fetch" "$record_path" \
          "$manifest_abs" "$finished_at"
      fi
    fi
  fi

  echo -e "WRAPPER_RESULT\t${exit_code}\t${prefix:-none}\t${unit_tag}"
  return "$exit_code"
}

# Fast, hash-free variant of is_processed for the batch pre-filter.
#
# Terminal rules match is_processed (skip. always; empty. only outside the run
# day; today's empty stays retriable), EXCEPT the manifest hash snapshot check:
# that would mean reading every manifest for every item, which is exactly the
# per-unit cost the pre-filter exists to avoid. The trade-off only matters when
# a parquet is rewritten out of band while its record survives -- the wrapper
# still runs the full is_processed for every unit it does execute, and
# `fetch_batch.sh --no-prefilter` gives the strict path when in doubt.
dfx::done::is_processed_fast() {  # <base> <filename> -> 0 when terminal
  local base="$1" filename="$2" record today finished
  [ -e "$base/skip.$filename.json" ] && return 0
  [ -e "$base/done.$filename.json" ] && return 0
  record="$base/empty.$filename.json"
  [ -e "$record" ] || return 1
  today="$(date -u +%Y-%m-%d)"
  finished="$(dfx::done::record_field "$record" finished_at)"
  case "$finished" in
    "$today"*) return 1 ;;   # today's empty may still fill in: retry
  esac
  return 0
}

dfx::done::clear() {
  local base="$1" filename="${2:-}" p
  if [ -n "$filename" ]; then
    for p in "$base"/*"$filename.json"; do
      [ -e "$p" ] && rm -f "$p"
    done
    return 0
  fi
  [ -d "$base" ] || return 0
  for p in "$base"/done.*.json "$base"/empty.*.json "$base"/fail.*.json "$base"/skip.*.json; do
    [ -e "$p" ] && rm -f "$p"
  done
  return 0
}

# Map (exit code, rows) -> checkpoint prefix. Echoes the prefix or an empty
# string when no record must be written (exit 130).
dfx::done::prefix_for_exit() {
  local code="$1" rows="${2:-}"
  case "$code" in
    0) [ "${rows:-0}" -gt 0 ] && printf 'done.' || printf 'empty.' ;;
    5) printf 'skip.' ;;
    130) printf '' ;;
    *) printf 'fail.' ;;
  esac
}

# Read one field from a manifest JSON. Echoes the raw JSON value or "".
dfx::done::manifest_field() {
  local manifest="$1" field="$2"
  [ -f "$manifest" ] || { printf ''; return 0; }
  dfx::done::load_json || { printf ''; return 0; }
  dsh::json::get "$manifest" ".${field} // empty" --default '' 2>/dev/null || printf ''
}

# Return 0 when a done record's data_hash snapshot disagrees with the
# manifest's authoritative hash. Legacy records without a hash, or a missing
# manifest, are treated as unknown and never invalidate a checkpoint.
dfx::done::hash_mismatch() {
  local record="$1" manifest="${2:-}"
  [ -n "$manifest" ] && [ -f "$manifest" ] || return 1
  dfx::py - "$record" "$manifest" <<'PYEOF'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        record_hash = json.load(fh).get("data_hash", "")
    with open(sys.argv[2], encoding="utf-8") as fh:
        manifest_hash = json.load(fh).get("data_hash", "")
except (OSError, ValueError, AttributeError):
    sys.exit(1)
record_hash = str(record_hash or "")
manifest_hash = str(manifest_hash or "")
sys.exit(0 if record_hash and manifest_hash and record_hash != manifest_hash else 1)
PYEOF
}

# Render the wrapper invocation as a JSON argv array for the done record.
# The script path and a --root under DFX_PROJECT_DIR are stored relative; an
# absolute root outside the project is kept as the actual invocation context.
dfx::done::command_json() {
  local script="$1"; shift
  dfx::py - "$script" "$@" <<'PYEOF'
import json
import os
import sys
from pathlib import Path

raw = sys.argv[1:]

def _native(value):
    # Git Bash hands /d/... paths to a Windows Python; map them to D:/...
    if len(value) > 2 and value[0] == "/" and value[2] == "/":
        return value[1].upper() + ":" + value[2:]
    return value

project = os.environ.get("DFX_PROJECT_DIR", "")
root = Path(_native(project)).resolve() if project else None

def rel(value):
    if root is None or not value:
        return value
    try:
        return Path(_native(value)).resolve().relative_to(root).as_posix() or "."
    except (OSError, ValueError):
        return value

argv = [rel(raw[0])]
i = 1
while i < len(raw):
    item = raw[i]
    if item == "--root" and i + 1 < len(raw):
        argv.append(item)
        argv.append(rel(raw[i + 1]))
        i += 2
        continue
    argv.append(item)
    i += 1
print(json.dumps(argv, ensure_ascii=False))
PYEOF
}

# Write one checkpoint record for the unit.
#
# usage: dfx::done::write <base> <filename> <prefix> <stage> <source> <type> \
#            <manifest_rel> <manifest_abs> <exit_code> <started_at> <finished_at> \
#            [cmd_json] [data_rel] [rebuilt]
#
# rows/status/error/data_hash are projected from <manifest_abs>; the record
# stores root-relative <manifest_rel> and <data_rel>, a data_hash snapshot,
# and the wrapper's own argv as <cmd_json>. Replaces any sibling variant
# first (mutual exclusion). A failure with no manifest yet still records with
# rows=0 / status="unknown".
dfx::done::write() {
  local base="$1" filename="$2" prefix="$3" stage="$4" source="$5" ftype="$6"
  local manifest_rel="$7" manifest_abs="$8" exit_code="$9" started_at="${10}" finished_at="${11}"

  [ -n "$prefix" ] || return 0
  "$DFX_PYTHON" - "$base" "$filename" "$prefix" "$stage" "$source" "$ftype" \
      "$manifest_rel" "$manifest_abs" "$exit_code" "$started_at" "$finished_at" \
      "${12:-[]}" "${13:-}" "${14:-0}" <<'PYEOF'
import json, os, sys
from pathlib import Path

args = sys.argv[1:15]
(base, filename, prefix, stage, source, ftype, manifest_rel, manifest_abs,
 exit_code, started_at, finished_at) = args[:11]
cmd_json = args[11] if len(args) > 11 else "[]"
data_rel = args[12] if len(args) > 12 else ""
rebuilt = len(args) > 13 and args[13] == "1"
if rebuilt:
    cmd_json = "[]"
base = Path(base)
manifest = Path(manifest_abs)

try:
    cmd = json.loads(cmd_json)
except (OSError, ValueError):
    cmd = []
if not isinstance(cmd, list):
    cmd = []

stored = {}
if manifest.is_file():
    try:
        with open(manifest, encoding="utf-8") as fh:
            stored = json.load(fh)
    except (OSError, ValueError):
        stored = {}

record = {
    "stage": stage,
    "unit": filename,
    "source": source,
    "type": ftype,
    "exit_code": int(exit_code),
    "status": stored.get("status", "unknown"),
    "rows": stored.get("rows", 0),
    "error": stored.get("error", ""),
    "started_at": started_at,
    "finished_at": finished_at,
    "manifest_path": manifest_rel,
    "data_path": data_rel,
    "data_hash": stored.get("data_hash", ""),
    "cmd": cmd,
    "rebuilt": rebuilt,
}

# Mutual exclusion: clear every variant of THIS unit before writing. A
# hist/loop type's date_key directory holds sibling units' records too —
# only records ending in {filename}.json belong to this unit.
if base.is_dir():
    for p in base.glob(f"*{filename}.json"):
        p.unlink()

target = base / f"{prefix}{filename}.json"
target.parent.mkdir(parents=True, exist_ok=True)
tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
try:
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, target)
finally:
    if tmp.exists():
        tmp.unlink()
print(target.as_posix())
PYEOF
}
