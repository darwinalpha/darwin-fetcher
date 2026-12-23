#scripts/lib/events.sh
# events.sh - wrapper-exit event emission (fire-and-forget capability).
#
# D25: after the wrapper writes a `done.` checkpoint, it publishes one event
# describing that fetch result to a durable queue. Nothing in this module
# consumes events or runs clean stages - it only provides the producer side.
#
# Contract:
#   - Emit ONLY when PREFIX == "done." (normal done AND exit-6 backfill).
#     empty./fail./skip./processed/exit-130/crash/dry-run never emit.
#   - Disabled by default: emission happens only when DFX_EVENT_QUEUE_DIR is
#     set. Unset means the capability is off and emit is a silent no-op.
#   - Queue failures are warnings only; they never change the fetch exit code.
#   - Payload is published atomically via dsh::queue::push (one spool file per
#     event), so concurrent wrappers never append to a shared file.
#   - Consumers dedupe by (task_id, data_hash); the queue is content-agnostic.

# Prevent double-sourcing.
if [ -n "${_DFX_EVENTS_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_EVENTS_LOADED=1

# Build the event JSON from the just-written done record + known wrapper
# context. The record is the snapshot authority (D23); manifest adds run_id.
# Usage: dfx::event::build_json <task_id> <event_kind> <record_file> \
#            <manifest_abs> <emitted_at>
dfx::event::build_json() {
  dfx::py - "$1" "$2" "$3" "$4" "$5" <<'PYEOF'
import json
import os
import sys
from pathlib import Path

task_id, event_kind, record_file, manifest_abs, emitted_at = sys.argv[1:6]

record = {}
try:
    with open(record_file, encoding="utf-8") as fh:
        record = json.load(fh)
except (OSError, ValueError):
    pass

manifest = {}
try:
    with open(manifest_abs, encoding="utf-8") as fh:
        manifest = json.load(fh)
except (OSError, ValueError):
    pass

# data_hash: the done snapshot is authoritative for the batch; fall back to
# the manifest when an older record lacks the field.
data_hash = record.get("data_hash") or manifest.get("data_hash") or ""
manifest_rel = record.get("manifest_path", "") or record.get("manifest", "")

# Root-relative path of the done record itself (consumers clean the unit it
# describes; kept absolute only when it lives outside the project root).
done_path = ""
try:
    record_path = Path(record_file).resolve()
    project = os.environ.get("DFX_PROJECT_DIR", "")
    if project:
        try:
            done_path = record_path.relative_to(Path(project).resolve()).as_posix()
        except ValueError:
            done_path = record_path.as_posix()
    else:
        done_path = record_path.as_posix()
except OSError:
    done_path = ""

event = {
    "task_id": task_id,
    "event_kind": event_kind,
    "source": record.get("source", ""),
    "type": record.get("type", ""),
    "date_key": Path(manifest_rel).parent.name if manifest_rel else "",
    "filename": record.get("unit", ""),
    "run_id": manifest.get("run_id", ""),
    "manifest_path": manifest_rel,
    "data_path": record.get("data_path", ""),
    "done_path": done_path,
    "data_hash": data_hash,
    "rows": record.get("rows", 0),
    "finished_at": record.get("finished_at", ""),
    "emitted_at": emitted_at,
}
sys.stdout.reconfigure(newline="\n")
print(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
PYEOF
}

# Publish one done event. Returns 0 always (warnings only), so callers can
# invoke it unconditionally after a successful checkpoint write.
#
# Usage: dfx::event::emit_done <task_id> <event_kind> <record_file> \
#            <manifest_abs> <finished_at>
dfx::event::emit_done() {
  local task_id="$1" event_kind="$2" record_file="$3" manifest_abs="$4" finished_at="$5"
  local queue_dir="${DFX_EVENT_QUEUE_DIR:-}"
  [ -n "$queue_dir" ] || return 0   # capability disabled

  local emitted_at
  emitted_at="$(dfx::now_iso)"

  local payload
  if ! payload="$(dfx::event::build_json "$task_id" "$event_kind" "$record_file" \
                    "$manifest_abs" "$emitted_at")"; then
    dfx::log::warn "event: failed to build payload for $task_id"
    return 0
  fi

  # Ensure darwin-shell queue module is available (reuse worker's loader when
  # present; otherwise load it the same way).
  if ! declare -F dsh::queue::push >/dev/null 2>&1; then
    if declare -F dfx::worker::load_dsh >/dev/null 2>&1; then
      dfx::worker::load_dsh >/dev/null 2>&1 || { dfx::log::warn "event: darwin-shell load failed"; return 0; }
      dsh::use queue >/dev/null 2>&1 || { dfx::log::warn "event: queue module load failed"; return 0; }
    else
      dfx::log::warn "event: queue module unavailable"
      return 0
    fi
  fi

  dsh::queue::init "$queue_dir" >/dev/null 2>&1 || {
    dfx::log::warn "event: cannot init queue $queue_dir"
    return 0
  }

  # Unique job id: task_id is stable across re-runs, so append a UUID to keep
  # every emitted event (consumers dedupe by task_id/data_hash). The slash in
  # UNIT_TAG is not queue-id safe, so sanitise it first.
  local job_id slug
  slug="$(printf '%s' "$task_id" | tr -c 'A-Za-z0-9._-' '_')"
  job_id="${slug}.$(dfx::py -c 'from uuid import uuid4; print(uuid4().hex)')"
  if printf '%s\n' "$payload" | dsh::queue::push "$queue_dir" "$job_id" >/dev/null 2>&1; then
    dfx::log::debug "EVENT $task_id: emitted $event_kind to queue"
  else
    dfx::log::warn "event: queue push failed for $task_id"
  fi
  return 0
}
