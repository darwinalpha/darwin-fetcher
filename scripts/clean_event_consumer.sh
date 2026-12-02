#!/usr/bin/env bash
# clean_event_consumer.sh - drain-once consumer of the clean event queue.
#
# Closes the clean event loop: clean_wrapper emits one event_kind=clean event
# per successful unit (D25 symmetry), this consumer drains that queue and
# maintains a per-(clean_type, source) watermark index so downstream stages
# (and humans) can query clean progress without scanning checkpoint trees:
#
#   data/done/clean/_watermark/{clean_type}/{source}.json
#     {clean_type, source, latest_date_key, latest_unit, latest_finished_at,
#      latest_rows, total_done, updated_at}
#
# One clean unit may produce several clean types (one output entry each); the
# watermark of every produced clean_type is bumped once per event. total_done
# therefore counts clean UNITS per clean_type, not output files.
#
# Semantics:
#   - drain-once: exits as soon as the queue has no pending job. Run from cron
#     or a watcher; the watermark is an aggregate index, so a crash simply
#     stalls progress until the next sweep (batch re-emits nothing, but the
#     next successful unit updates the file again; --rebuild is the backstop).
#   - foreign payloads (event_kind != clean, e.g. fetch events in a shared
#     queue) are acked untouched.
#   - payloads without done_path or with an unreadable record fail (per-job,
#     parked in failed/); they never abort the drain.
#
# Usage:
#   clean_event_consumer.sh --queue DIR [--root DIR] [--max N]
#
# Exit codes: 0 drained (failures are per-job, parked in failed/), 2 usage.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh
. "$SCRIPT_DIR/lib/common.sh"
# shellcheck source=lib/worker.sh
. "$SCRIPT_DIR/lib/worker.sh"

QUEUE=""; ROOT=""; MAX=""

usage() {
  grep '^#' "$0" | sed 's/^# \{0,1\}//' >&2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --queue) QUEUE="$2"; shift 2 ;;
    --root) ROOT="$2"; shift 2 ;;
    --max) MAX="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) dfx::log "unknown argument: $1"; usage; exit 2 ;;
  esac
done

[ -n "$QUEUE" ] || { usage; exit 2; }
ROOT="$(cd "${ROOT:-.}" && pwd)"

# darwin-shell queue module (same loader the worker tier uses).
if ! declare -F dsh::queue::lease >/dev/null 2>&1; then
  dfx::worker::load_dsh >/dev/null 2>&1 || { dfx::log "cannot load darwin-shell"; exit 2; }
  dsh::use queue >/dev/null 2>&1 || { dfx::log "cannot load queue module"; exit 2; }
fi
dsh::queue::init "$QUEUE" >/dev/null 2>&1

# ---- one job: lease -> update watermarks -> settle ----
# Job payload: JSON with done_path (root-relative or absolute clean done
# record), event_kind=clean, task_id.
handle_job() {  # <job_id>
  local id="$1"
  local payload="$QUEUE/leased/$id.json"
  local parsed done_path kind task_id
  parsed="$(dfx::py - "$payload" <<'PYEOF'
import json, sys

sys.stdout.reconfigure(newline="\n")

try:
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    payload = {}
print(str(payload.get("done_path", "")))
print(str(payload.get("event_kind", "")))
print(str(payload.get("task_id", "")))
PYEOF
)" || parsed=""
done_path="$(printf '%s\n' "$parsed" | sed -n '1p')"
kind="$(printf '%s\n' "$parsed" | sed -n '2p')"
task_id="$(printf '%s\n' "$parsed" | sed -n '3p')"

  # Foreign payloads (fetch events in a shared queue, future kinds): ack.
  case "$kind" in
    clean) ;;
    *) dfx::log "WATERMARK ack $id: foreign event_kind=$kind"; return 0 ;;
  esac

  if [ -z "$done_path" ]; then
    dfx::log "WATERMARK fail $id ($task_id): payload has no done_path (legacy event)"
    return 1
  fi

  # Resolve done_path: absolute as-is (POSIX "/" or Windows drive "C:/");
  # otherwise --root-relative (production layout), then project-relative.
  local resolved="$done_path"
  case "$done_path" in
    /*|[A-Za-z]:[\\/]*) ;;
    *)
      if [ -f "$ROOT/$done_path" ]; then
        resolved="$ROOT/$done_path"
      elif [ -n "${DFX_PROJECT_DIR:-}" ] && [ -f "$DFX_PROJECT_DIR/$done_path" ]; then
        resolved="$DFX_PROJECT_DIR/$done_path"
      else
        resolved="$ROOT/$done_path"
      fi
      ;;
  esac
  if [ ! -f "$resolved" ]; then
    dfx::log "WATERMARK fail $id ($task_id): clean done record not found: $done_path"
    return 1
  fi

  local now
  now="$(dfx::now_iso)"

  if dfx::py - "$resolved" "$ROOT" "$now" <<'PYEOF'
import json, os, sys
from pathlib import Path

sys.stdout.reconfigure(newline="\n")

record_path, root, now = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
try:
    record = json.load(open(record_path, encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"unreadable clean done record: {exc}", file=sys.stderr)
    sys.exit(1)

outputs = record.get("outputs") or []
if not outputs:
    print("clean done record has no outputs", file=sys.stderr)
    sys.exit(1)

source = str(record.get("source", ""))
if not source:
    print("clean done record has no source", file=sys.stderr)
    sys.exit(1)

# Aggregate facts; a unit's outputs may span several clean types.
rows_by_type: dict[str, int] = {}
for entry in outputs:
    ct = str(entry.get("clean_type", ""))
    if ct:
        rows_by_type[ct] = max(rows_by_type.get(ct, 0), int(entry.get("rows") or 0))

date_key = str(record.get("date_key", ""))
unit = str(record.get("unit", ""))
finished_at = str(record.get("finished_at", "") or now)

watermark_root = root / "data/done/clean/_watermark"
for clean_type, rows in rows_by_type.items():
    wm_path = watermark_root / clean_type / f"{source}.json"
    wm_path.parent.mkdir(parents=True, exist_ok=True)
    wm = {}
    try:
        wm = json.loads(wm_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        wm = {}
    wm.update({
        "clean_type": clean_type,
        "source": source,
        "latest_date_key": date_key or wm.get("latest_date_key", ""),
        "latest_unit": unit or wm.get("latest_unit", ""),
        "latest_finished_at": finished_at or wm.get("latest_finished_at", ""),
        "latest_rows": rows,
        "total_done": int(wm.get("total_done") or 0) + 1,
        "updated_at": now,
    })
    tmp = wm_path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(wm, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, wm_path)
PYEOF
  then
    dfx::log "WATERMARK ok $id ($task_id)"
    return 0
  else
    dfx::log "WATERMARK fail $id ($task_id): watermark update failed"
    return 1
  fi
}

# ---- drain loop ----
CONSUMED=0; ACKED=0; FAILED=0
while :; do
  if [ -n "$MAX" ] && [ "$CONSUMED" -ge "$MAX" ]; then
    dfx::log "WATERMARK max=$MAX reached, stopping"
    break
  fi
  JOB_ID="$(dsh::queue::lease "$QUEUE")" || break   # queue empty -> done
  CONSUMED=$((CONSUMED + 1))
  if handle_job "$JOB_ID"; then
    dsh::queue::ack "$QUEUE" "$JOB_ID" && ACKED=$((ACKED + 1))
  else
    dsh::queue::fail "$QUEUE" "$JOB_ID" && FAILED=$((FAILED + 1))
  fi
done

dfx::log "WATERMARK drained: consumed=$CONSUMED acked=$ACKED failed=$FAILED"
# Per-job failures are parked in failed/ by design; the drain itself always
# succeeded, so the exit code reflects only consumer-level errors.
exit 0
