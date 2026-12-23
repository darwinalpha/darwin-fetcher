#!/usr/bin/env bash
#scripts/utils/clean_event_consumer.sh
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
#     next successful unit updates the file again).
#   - --rebuild: ignore the queue and reconstruct every watermark from the
#     clean done tree (recomputes total_done, drops stale (ct, source) pairs).
#     This is the backstop for a lost or stalled index; no event is consumed.
#   - foreign payloads (event_kind != clean, e.g. fetch events in a shared
#     queue) are acked untouched.
#   - payloads without done_path or with an unreadable record fail (per-job,
#     parked in failed/); they never abort the drain.
#
# Usage:
#   scripts/utils/clean_event_consumer.sh --queue DIR [--root DIR] [--max N]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#   scripts/utils/clean_event_consumer.sh --rebuild [--root DIR]
#
# Exit codes: 0 drained/rebuilt (failures are per-job, parked in failed/), 2 usage.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/../lib"
# shellcheck source=../lib/common.sh
. "$LIB_DIR/common.sh"
# shellcheck source=../lib/worker.sh
. "$LIB_DIR/worker.sh"
# shellcheck source=../lib/watermark.sh
. "$LIB_DIR/watermark.sh"

QUEUE=""; ROOT=""; MAX=""; REBUILD=0; TEST_DIR=""

usage() {
  # Only the leading comment block is the user-facing help; inline comments
  # further down are implementation notes and must not leak into it.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

dfx::cli::begin clean_event_consumer
dfx::cli::value clean_event_consumer queue --into QUEUE --help 'Event queue directory'
dfx::cli::value clean_event_consumer root --into ROOT --help 'Project root'
dfx::cli::value clean_event_consumer test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::value clean_event_consumer max --into MAX --help 'Max events to consume'
dfx::cli::flag  clean_event_consumer rebuild --into REBUILD_FLAG --help 'Rebuild watermark from data'
dfx::cli::finish clean_event_consumer usage REBUILD_FLAG -- "$@" || exit $?

[ "$REBUILD" -eq 1 ] || [ -n "$QUEUE" ] || { usage; exit 2; }
# --test DIR (full isolation) and --root are mutually exclusive.
if [ -n "$TEST_DIR" ] && [ -n "$ROOT" ]; then
  dfx::log::error "--test and --root are mutually exclusive"
  usage
  exit 2
fi
if [ -n "$TEST_DIR" ]; then
  TEST_DIR="$(dfx::test::root "$TEST_DIR")" || exit 2
  ROOT="$TEST_DIR"
  dfx::test::export_env "$TEST_DIR"
else
  ROOT="$(cd "${ROOT:-.}" && pwd)"
fi
# In --test mode, default the queue to the sandbox fetch-done spool so a
# single --test DIR also isolates the event queue (callers may override).
if [ -n "$TEST_DIR" ] && [ -n "$DFX_EVENT_QUEUE_DIR" ]; then
  QUEUE="${QUEUE:-$DFX_EVENT_QUEUE_DIR}"
fi


# Business logging: leveled + persisted (DFX_LOG_FILE is inherited when a
# batch owns the run, so watermark updates share the same log file).
dfx::log::init --root "$ROOT" --name clean-event-consumer || true

if [ "$REBUILD" -eq 1 ]; then
  if stats="$(dfx::watermark::rebuild "$ROOT" "$(dfx::now_iso)")"; then
    dfx::log "WATERMARK rebuilt: $stats"
    exit 0
  fi
  dfx::log::error "WATERMARK rebuild failed"
  exit 2
fi

# darwin-shell queue module (same loader the worker tier uses).
if ! declare -F dsh::queue::lease >/dev/null 2>&1; then
  dfx::worker::load_dsh >/dev/null 2>&1 || { dfx::log::error "cannot load darwin-shell"; exit 2; }
  dsh::use queue >/dev/null 2>&1 || { dfx::log::error "cannot load queue module"; exit 2; }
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
    dfx::log::error "WATERMARK fail $id ($task_id): payload has no done_path (legacy event)"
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
    dfx::log::error "WATERMARK fail $id ($task_id): clean done record not found: $done_path"
    return 1
  fi

  local now
  now="$(dfx::now_iso)"

  if dfx::watermark::update "$resolved" "$ROOT" "$now"; then
    dfx::log "WATERMARK ok $id ($task_id)"
    return 0
  else
    dfx::log::error "WATERMARK fail $id ($task_id): watermark update failed"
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
