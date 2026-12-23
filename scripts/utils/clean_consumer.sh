#!/usr/bin/env bash
#scripts/utils/clean_consumer.sh
# clean_consumer.sh - drain-once consumer of the fetch-done event queue.
#
# The low-latency entry into the clean stage: fetch_wrapper emits a done
# event per successful unit (D25), this consumer drains that queue by
# leasing each job and running the same clean_wrapper.sh unit path the
# batch uses. Idempotency is the wrapper's freshness gate (a fresh unit is
# exit 6 -> ack); a crash mid-unit leaves the job leased and the clean
# checkpoint absent, so the next sweep re-clean safely.
#
# Semantics:
#   - drain-once: exits as soon as the queue has no pending job. Run it from
#     cron or a watcher; batch remains the reconciliation backstop.
#   - foreign payloads (event_kind != fetch/backfill, e.g. clean events in a
#     shared queue) are acked untouched.
#   - legacy payloads without done_path are settled as failed (they predate
#     the field; the batch sweep covers their units).
#   - leases older than DFX_QUEUE_LEASE_MINUTES (default 15) are reclaimed to
#     pending before draining, recovering jobs left by a crashed consumer.
#
# Usage:
#   scripts/utils/clean_consumer.sh --queue DIR [--root DIR] [--csv] [--dry-run] [--max N]
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#
# Options:
#   --queue DIR   fetch-done event queue (required; same dir the fetch
#                 wrapper's DFX_EVENT_QUEUE_DIR points at)
#   --max N       stop after N jobs (default: unlimited, drain until empty)
#
# Exit codes: 0 drained (failures are per-job, parked in failed/), 2 usage.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/../lib"
# shellcheck source=../lib/common.sh
. "$LIB_DIR/common.sh"
# shellcheck source=../lib/done.sh
. "$LIB_DIR/done.sh"
# shellcheck source=../lib/clean_done.sh
. "$LIB_DIR/clean_done.sh"
# shellcheck source=../lib/worker.sh
. "$LIB_DIR/worker.sh"

QUEUE=""; ROOT=""; CSV=0; DRY_RUN=0; MAX=""; TEST_DIR=""

usage() {
  # Only the leading comment block is the user-facing help; inline comments
  # further down are implementation notes and must not leak into it.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

dfx::cli::begin clean_consumer
dfx::cli::value clean_consumer queue --into QUEUE --help 'Event queue directory'
dfx::cli::value clean_consumer root --into ROOT --help 'Project root'
dfx::cli::value clean_consumer test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::value clean_consumer max --into MAX --help 'Max events to consume'
dfx::cli::flag  clean_consumer csv --into CSV_FLAG --help 'Write CSV alongside parquet'
dfx::cli::flag  clean_consumer dry-run --into DRY_RUN_FLAG --help 'No writes'
dfx::cli::finish clean_consumer usage CSV_FLAG DRY_RUN_FLAG -- "$@" || exit $?

[ -n "$QUEUE" ] || { usage; exit 2; }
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

WRAPPER="$SCRIPT_DIR/../clean_wrapper.sh"

# Business logging: leveled + persisted (DFX_LOG_FILE is inherited when the
# batch owns the run, so the inline drains share the batch log).
dfx::log::init --root "$ROOT" --name clean-consumer || true

# darwin-shell queue module (same loader the worker tier uses).
if ! declare -F dsh::queue::lease >/dev/null 2>&1; then
  dfx::worker::load_dsh >/dev/null 2>&1 || { dfx::log::error "cannot load darwin-shell"; exit 2; }
  dsh::use queue >/dev/null 2>&1 || { dfx::log::error "cannot load queue module"; exit 2; }
fi
dsh::queue::init "$QUEUE" >/dev/null 2>&1

# A consumer killed between lease and ack would strand its job in leased/
# forever. Both the per-unit drain and the batch-end sweep come through here,
# so reclaim stale leases once at startup. A still-live consumer's fresh
# lease is left alone; job handling stays idempotent via the freshness gate.
LEASE_MINUTES="${DFX_QUEUE_LEASE_MINUTES:-15}"
if REAPED="$(dsh::queue::reap "$QUEUE" --age-minutes "$LEASE_MINUTES")"; then
  if [[ "$REAPED" =~ ^[0-9]+$ ]] && [ "$REAPED" -gt 0 ]; then
    dfx::log "CONSUMER reaped=$REAPED stale lease(s) older than ${LEASE_MINUTES}m"
  fi
else
  dfx::log::warn "CONSUMER reap failed (continuing)"
fi

# ---- one job: lease -> clean -> settle ----
# Job payload: JSON with done_path (root-relative fetch done record),
# event_kind, task_id, data_hash.
JOB_ID=""
PAYLOAD_FILE=""
PAYLOAD_TEXT=""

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

  # Foreign payloads (clean events in a shared queue, future kinds): ack.
  case "$kind" in
    fetch|backfill) ;;
    *) dfx::log "CONSUMER ack $id: foreign event_kind=$kind"; return 0 ;;
  esac

  if [ -z "$done_path" ]; then
    dfx::log::error "CONSUMER fail $id ($task_id): payload has no done_path (legacy event)"
    return 1
  fi

  # Resolve done_path: absolute as-is (POSIX "/" or Windows drive "C:/");
  # otherwise --root-relative (the production layout, where root == the
  # project that emitted the event), then project-relative (emitter root
  # != this --root).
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
    dfx::log::error "CONSUMER fail $id ($task_id): fetch done record not found: $done_path"
    return 1
  fi

  # Cheap pre-gate (B6): a fresh clean unit is acked without starting the
  # python clean tier. One drain can carry every event of a date and only the
  # first of them changes anything, so paying a full clean start-up (~1.6s per
  # event) dominated bulk runs. Same rule as the wrapper gate
  # (dfx::clean::is_fresh), just without the interpreter.
  local manifest_rel unit_date_key unit_filename unit_base
  manifest_rel="$(dfx::done::record_field "$resolved" manifest_path)"
  [ -n "$manifest_rel" ] || manifest_rel="$(dfx::done::record_field "$resolved" manifest)"
  if [ -n "$manifest_rel" ]; then
    # Mirror clean_wrapper's projection: the manifest path owns the clean
    # unit's date_key and filename coordinate.
    unit_date_key="$(basename "$(dirname "$manifest_rel")")"
    unit_filename="$(basename "$manifest_rel")"
    unit_filename="${unit_filename%.parquet.meta.json}"
    unit_base="$(dfx::clean::base_path "$ROOT" \
      "$(dfx::done::record_field "$resolved" source)" \
      "$(dfx::done::record_field "$resolved" type)" "$unit_date_key")"
    if dfx::clean::is_fresh "$unit_base" "$unit_filename" "$resolved"; then
      dfx::log "CONSUMER ack $id ($task_id): clean checkpoint fresh"
      return 0
    fi
  fi

  local extra_args=()
  [ "$CSV" -eq 1 ]     && extra_args+=(--csv)
  [ "$DRY_RUN" -eq 1 ] && extra_args+=(--dry-run)

  local out rc
  # D26: pass the root-relative path; the wrapper cd's to --root, so the done
  # record's cmd snapshot stores a relative --fetch-done instead of an absolute
  # /opt/darwin/... path. `resolved` is still used above for the existence gate.
  local pass_path
  case "$done_path" in
    /*|[A-Za-z]:[\\/]*)
      pass_path="$(dfx::path::relative "$ROOT" "$resolved")" ;;
    *) pass_path="$done_path" ;;
  esac
  out="$(bash "$WRAPPER" --fetch-done "$pass_path" --root "$ROOT" \
        "${extra_args[@]}" 2>&1)"
  rc=$?
  printf '%s\n' "$out" | grep -a '^WRAPPER_RESULT' | tail -1

  case "$rc" in
    0|5|6)
      [ "$rc" -ne 0 ] && dfx::log "CONSUMER ack $id ($task_id): wrapper exit $rc"
      return 0
      ;;
    *)
      dfx::log::error "CONSUMER fail $id ($task_id): wrapper exit $rc"
      return 1
      ;;
  esac
}

# ---- drain loop ----
CONSUMED=0; ACKED=0; FAILED=0
while :; do
  if [ -n "$MAX" ] && [ "$CONSUMED" -ge "$MAX" ]; then
    dfx::log "CONSUMER max=$MAX reached, stopping"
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

dfx::log "CONSUMER drained: consumed=$CONSUMED acked=$ACKED failed=$FAILED"
# Per-job failures are parked in failed/ by design; the drain itself always
# succeeded, so the exit code reflects only consumer-level errors.
exit 0
