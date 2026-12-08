#scripts/lib/derive_done.sh
# derive_done.sh - the derive-stage checkpoint contract.
#
# One derive unit = one (derived_clean_type, trade_date) pair. The done tree
# mirrors the batch's unit coordinates:
#   data/done/derive/{date}/{prefix}{ct}.json
# with date = compact YYYYMMDD. Prefixes are the same four as select (done./
# empty./skip./fail.), with one semantic shift:
#
#   Freshness is DEPS-based, not input-based. A derive unit's inputs are its
#   contract's depends_on select outputs (at lag 0 = same date, lag 1 = the
#   previous trade date). The unit must re-run when any dep's select output
#   changed. The batch scan (derive_done_scan.py) defines:
#     input_latest_mtime = max dep parquet mtime covering this unit
#   and the diff test stays the stage-1 shape "dep_mtime > recorded -> run",
#   so a stale unit is one whose deps moved after the last derive ran.
#   skip. is always terminal; fail. is never terminal.
#
# Field boundary (mirrors select_done.sh):
#   derive sidecar manifest (python-owned) = output facts per clean_type:
#     rows, deps snapshot, fields_formula, consistency, timestamps.
#   derive done record (wrapper-owned) = unit snapshot: clean_type, date,
#     input_latest_mtime (= deps max mtime), outputs[], cmd argv.

# Guard against double-sourcing.
if [ -n "${_DFX_DERIVE_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_DERIVE_DONE_LOADED=1

DFX_DERIVE_DONE_DIR="${DARWIN_FETCHER_DERIVE_DONE_DIR:-${DFX_DERIVE_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/derive}}"
export DFX_DERIVE_DONE_DIR

# 0 when the derive unit must NOT re-run: same rule as select, but the
# compared mtime is the max dep parquet mtime the batch computed.
# $1=base $2=filename $3=deps_latest_mtime
dfx::derive::is_fresh() {
  local base="$1" filename="$2" want_mtime="$3" p
  local record_mtime
  for p in "$base/done.$filename.json" "$base/empty.$filename.json" "$base/skip.$filename.json"; do
    [ -e "$p" ] || continue
    case "${p##*/}" in
      skip.*) return 0 ;;
      done.*|empty.*)
        record_mtime="$(dfx::done::record_field "$p" input_latest_mtime)"
        [ -n "$want_mtime" ] || return 1            # mtime unknown: never trust
        [ "$record_mtime" = "$want_mtime" ] || return 1
        return 0
        ;;
    esac
  done
  return 1
}

# Remove every checkpoint variant of one derive unit.
dfx::derive::clear() {  # <base> <filename>
  local p
  for p in "$1"/*"$2.json"; do
    [ -e "$p" ] && rm -f "$p"
  done
  return 0
}

# Write one derive checkpoint record. Replaces any sibling variant of THIS
# unit first (mutual exclusion, same rule as fetch/clean/select).
#
# usage: dfx::derive::write <base> <filename> <prefix> <unit> <date> <ct> \
#            <deps_latest_mtime> <exit_code> <started_at> <finished_at> \
#            <outputs_json> <cmd_json> [rebuilt]
#
# Identical record shape to dfx::select::write except stage = "derive".
dfx::derive::write() {
  local base="$1" filename="$2" prefix="$3" unit="$4" date="$5" ct="$6"
  local deps_mtime="$7" exit_code="${8}" started_at="${9}" finished_at="${10}"
  local outputs_json="${11}" cmd_json="${12}" rebuilt="${13:-0}"

  [ -n "$prefix" ] || return 0
  "$DFX_PYTHON" - "$base" "$filename" "$prefix" "$unit" "$date" "$ct" \
      "$deps_mtime" "$exit_code" "$started_at" "$finished_at" \
      "$outputs_json" "$cmd_json" "$rebuilt" <<'PYEOF'
import json, os, sys
from pathlib import Path

args = sys.argv[1:14]
(base, filename, prefix, unit, date, ct, deps_mtime,
 exit_code, started_at, finished_at,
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
    "stage": "derive",
    "unit": unit,
    "date": date,
    "clean_type": ct,
    "input_latest_mtime": int(float(deps_mtime)) if deps_mtime else 0,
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
