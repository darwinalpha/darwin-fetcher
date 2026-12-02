# clean_done.sh - the clean-stage checkpoint contract.
#
# One clean unit = one fetch done record. The clean done tree mirrors the
# fetch done tree with the stage segment swapped (fetch -> clean):
#   data/done/clean/{source}/{type}/{date_key}/{prefix}{filename}.json
# where date_key and filename are copied from the fetch record's raw manifest
# (daily: {date_c}; hist: {start}_{end} + symbol stem), so a fetch unit and
# its clean unit share coordinates by construction.
#
# Freshness (the clean counterpart of D22 -- hash-first, no mtime):
#   done.  terminal ONLY while source_data_hash == the fetch record's
#          data_hash AND fingerprint == the current contract+rules
#          fingerprint. Either disagreement means the unit must re-clean.
#   empty. terminal for the same fingerprint+hash (cleaning a pinned input
#          is deterministic; there is no upstream publish delay here).
#   skip.  always terminal.  fail.  never terminal (always retried).
# Exit 130 (interrupted) writes nothing.
#
# Field boundary (mirrors fetch, D23):
#   clean sidecar manifests (python-owned) = output facts per clean_type:
#     rows, columns, data_hash, params, timestamps.
#   clean done record (wrapper-owned) = unit snapshot: fetch_done reference,
#     source_data_hash, fingerprint, outputs[], cmd argv, projected facts.

# Guard against double-sourcing.
if [ -n "${_DFX_CLEAN_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_CLEAN_DONE_LOADED=1

DFX_CLEAN_DONE_DIR="${DARWIN_FETCHER_CLEAN_DONE_DIR:-data/done/clean}"

dfx::clean::base_path() {  # <root> <source> <type> <date_key>
  printf '%s/%s/%s/%s/%s' "$1" "$DFX_CLEAN_DONE_DIR" "$2" "$3" "$4"
}

# The fetch done record this clean unit mirrors (same coordinates, fetch
# stage). Echoes the absolute path; does not check existence.
dfx::clean::fetch_done_for() {  # <root> <source> <type> <date_key> <filename>
  printf '%s/data/done/fetch/%s/%s/%s/done.%s.json' "$1" "$2" "$3" "$4" "$5"
}

# 0 when the clean unit must NOT re-run:
#   - done./skip. present and fresh (hash + fingerprint agree)
#   - empty. present and fresh
#   - fail. never counts as processed
# $1=base $2=filename $3=fetch_done_abs $4=current_fingerprint
dfx::clean::is_fresh() {
  local base="$1" filename="$2" fetch_done="$3" fingerprint="$4" p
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
        [ "$(dfx::done::record_field "$p" fingerprint)" = "$fingerprint" ] || return 1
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

# Write one clean checkpoint record. Replaces any sibling variant of THIS
# unit first (mutual exclusion, same rule as fetch).
#
# usage: dfx::clean::write <base> <filename> <prefix> <unit> <source> <type> \
#            <fetch_done_rel> <fetch_manifest_rel> <source_data_hash> \
#            <fingerprint> <exit_code> <started_at> <finished_at> \
#            <outputs_json> <cmd_json> [rebuilt]
#
# rows are summed from outputs_json; status follows the prefix. The record
# projects manifest_path/date_key from the fetch raw manifest so D25's
# event builder can fill payloads without special-casing the clean stage.
dfx::clean::write() {
  local base="$1" filename="$2" prefix="$3" unit="$4" source="$5" ftype="$6"
  local fetch_done_rel="$7" fetch_manifest_rel="$8" source_hash="$9" fingerprint="${10}"
  local exit_code="${11}" started_at="${12}" finished_at="${13}"
  local outputs_json="${14}" cmd_json="${15}" rebuilt="${16:-0}"

  [ -n "$prefix" ] || return 0
  "$DFX_PYTHON" - "$base" "$filename" "$prefix" "$unit" "$source" "$ftype" \
      "$fetch_done_rel" "$fetch_manifest_rel" "$source_hash" "$fingerprint" \
      "$exit_code" "$started_at" "$finished_at" "$outputs_json" "$cmd_json" "$rebuilt" <<'PYEOF'
import json, os, sys
from pathlib import Path

args = sys.argv[1:17]
(base, filename, prefix, unit, source, ftype, fetch_done_rel, fetch_manifest_rel,
 source_hash, fingerprint, exit_code, started_at, finished_at,
 outputs_json, cmd_json, rebuilt) = args
rebuilt = rebuilt == "1"
if rebuilt:
    cmd_json = "[]"
base = Path(base)

try:
    cmd = json.loads(cmd_json)
except (OSError, ValueError):
    cmd = []
if not isinstance(cmd, list):
    cmd = []
try:
    outputs = json.loads(outputs_json)
except (OSError, ValueError):
    outputs = []
if not isinstance(outputs, list):
    outputs = []

rows = sum(int(o.get("rows", 0)) for o in outputs if isinstance(o, dict))
status = {"done.": "success", "empty.": "empty", "skip.": "skipped", "fail.": "failed"}.get(prefix, "unknown")

record = {
    "schema_version": "1",
    "stage": "clean",
    "unit": unit,
    "source": source,
    "type": ftype,
    "fetch_done": fetch_done_rel,
    # Context projection for the D25 event builder: the fetch raw manifest
    # this unit cleaned (the clean outputs carry their own sidecars).
    "manifest_path": fetch_manifest_rel,
    "date_key": Path(fetch_manifest_rel).parent.name if fetch_manifest_rel else "",
    "source_data_hash": source_hash,
    "fingerprint": fingerprint,
    "exit_code": int(exit_code),
    "status": status,
    "rows": rows,
    "outputs": outputs,
    "error": "",
    "started_at": started_at,
    "finished_at": finished_at,
    "cmd": cmd,
    "rebuilt": rebuilt,
}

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
