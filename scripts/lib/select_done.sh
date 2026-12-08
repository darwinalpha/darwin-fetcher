#scripts/lib/select_done.sh
# select_done.sh - the select-stage checkpoint contract.
#
# One select unit = one (clean_type, trade_date) pair. The done tree mirrors
# the batch's unit coordinates:
#   data/done/select/{date}/{prefix}{ct}.json
# with date = compact YYYYMMDD. Exactly one prefix per unit, mutually
# exclusive:
#   done.  success with rows > 0      (exit 0)
#   empty. success with rows == 0     (exit 0)
#   skip.  permanently skipped        (exit 5: no data covers this date)
#   fail.  retryable failure          (exit 1/2/3/4/7 and unknown)
# Exit 130 (interrupted) writes nothing. Exit 6 is resolved by the caller
# (idempotent done. backfill after verifying the output exists).
#
# Freshness is two-tiered (mirrors clean, D24):
#   scan tier (select_batch.sh): stat-only find -printf '%T@' over
#     data/clean/{ct}/{source}/{date_key}/*.parquet (via clean_parquet_scan.py)
#     joined against data/done/select (via select_done_scan.py). A unit is
#     STALE when its done record is missing or older than the newest clean
#     parquet mtime covering that date.
#   wrapper tier (select_wrapper.sh): authoritative gate -- done./empty. are
#     terminal only while input_latest_mtime == the current max clean mtime.
#     Disagreement means the unit must re-select. skip. is always terminal.
#     fail. is never terminal (always retried).
#
# Field boundary (mirrors clean, D23):
#   select sidecar manifests (python-owned) = output facts per clean_type:
#     rows, columns, data_hash, sources, conflicts, params, timestamps.
#   select done record (wrapper-owned) = unit snapshot: clean_type, date,
#     input_latest_mtime, outputs[], cmd argv, projected facts.

# Guard against double-sourcing.
if [ -n "${_DFX_SELECT_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_SELECT_DONE_LOADED=1

DFX_SELECT_DONE_DIR="${DARWIN_FETCHER_SELECT_DONE_DIR:-${DFX_SELECT_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/select}}"
export DFX_SELECT_DONE_DIR

# 0 when the select unit must NOT re-run:
#   - done./empty. present and fresh (input_latest_mtime agrees)
#   - skip. always terminal
#   - fail. never counts as processed
# $1=base $2=filename $3=input_latest_mtime
dfx::select::is_fresh() {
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

# Remove every checkpoint variant of one select unit.
dfx::select::clear() {  # <base> <filename>
  local p
  for p in "$1"/*"$2.json"; do
    [ -e "$p" ] && rm -f "$p"
  done
  return 0
}

# Write one select checkpoint record. Replaces any sibling variant of THIS
# unit first (mutual exclusion, same rule as fetch/clean).
#
# usage: dfx::select::write <base> <filename> <prefix> <unit> <date> <ct> \
#            <input_latest_mtime> <exit_code> <started_at> <finished_at> \
#            <outputs_json> <cmd_json> [rebuilt]
#
# rows are summed from outputs_json; status follows the prefix.
dfx::select::write() {
  local base="$1" filename="$2" prefix="$3" unit="$4" date="$5" ct="$6"
  local input_mtime="$7" exit_code="${8}" started_at="${9}" finished_at="${10}"
  local outputs_json="${11}" cmd_json="${12}" rebuilt="${13:-0}"

  [ -n "$prefix" ] || return 0
  "$DFX_PYTHON" - "$base" "$filename" "$prefix" "$unit" "$date" "$ct" \
      "$input_mtime" "$exit_code" "$started_at" "$finished_at" \
      "$outputs_json" "$cmd_json" "$rebuilt" <<'PYEOF'
import json, os, sys
from pathlib import Path

args = sys.argv[1:14]
(base, filename, prefix, unit, date, ct, input_mtime,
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
    "stage": "select",
    "unit": unit,
    "date": date,
    "clean_type": ct,
    "input_latest_mtime": int(float(input_mtime)) if input_mtime else 0,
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
