#!/usr/bin/env bash
# scripts/utils/rotate_logs.sh
# Archive the previous day's logs into <log_dir>/old/<date> (D27).
#
# Run once a day, shortly after midnight (e.g. cron at 00:05). Every top-level
# *.log file under the log directory is moved into old/<date>/ and immediately
# recreated empty, so the next day starts with fresh logs at the same paths.
#
#   crontab: 5 0 * * * /opt/darwin/scripts/utils/rotate_logs.sh --root /opt/darwin
#   --test DIR         isolated sandbox: redirect data, logs, queue, locks and worker
#                 state into DIR (mutually exclusive with --root)
#   --debug           enable DEBUG log level
#
# Rotation uses `mv` + recreate, NOT copytruncate: for a live writer the old
# inode stays intact in the archive and it keeps appending there until it
# reopens; a fresh `: > file` is created at the original path for the next
# run. This avoids copying the very large wrapper logs (100 MB+) and avoids a
# truncate race that would tear a half-written line.
#
# Semantics:
#   - default date is yesterday; --date YYYY-MM-DD overrides (manual backfill).
#   - if old/<date>/ already exists the whole run is a no-op: a manual rotate
#     (or a second cron fire) must not move today's logs into a stale folder.
#   - the archive marker is created even when there are no logs to move, so an
#     empty day still records that rotation happened.
#   - zero-byte logs are skipped (nothing to preserve), a concurrent run is
#     excluded via the shared flock helper, and --dry-run prints the plan only.
#
# Usage:
#   scripts/utils/rotate_logs.sh [--date YYYY-MM-DD] [--log-dir DIR] [--root DIR] [--dry-run]
#
# Options:
#   --date YYYY-MM-DD  archive date (default: yesterday)
#   --log-dir DIR      log directory (default: $DFX_LOG_DIR or $DFX_RUN_DIR/logs)
#   --root DIR         project root (cd here before resolving relative paths)
#   --dry-run          print what would happen, write nothing
#
# Exit codes: 0 rotated / skipped / nothing to do, 2 usage or write error.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR="$SCRIPT_DIR/../lib"
# shellcheck source=../lib/common.sh
. "$LIB_DIR/common.sh"

DATE=""; LOG_DIR=""; ROOT=""; DRY_RUN=0; TEST_DIR=""

usage() {
  # Only the leading comment block is the user-facing help.
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0" >&2
}

dfx::cli::begin rotate_logs
dfx::cli::value rotate_logs date --into DATE --help 'Archive date YYYY-MM-DD (default: yesterday)'
dfx::cli::value rotate_logs log-dir --into LOG_DIR --help 'Log directory'
dfx::cli::value rotate_logs root --into ROOT --help 'Project root'
dfx::cli::value rotate_logs test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation)'
dfx::cli::flag  rotate_logs dry-run --into DRY_RUN_FLAG --help 'Print plan, write nothing'
dfx::cli::finish rotate_logs usage DRY_RUN_FLAG -- "$@" || exit $?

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
  ROOT="$(cd "${ROOT:-$DFX_PROJECT_DIR}" && pwd)"
fi

dfx::cd_root "$ROOT" || exit 2

# The rotator is infrastructure, not a pipeline unit: emit to stderr only so
# it never writes a rotate.log that would itself be archived on the next run.
dfx::log::init --stderr-only --name rotate-logs || true

if [ -z "$DATE" ]; then
  DATE="$(date -d yesterday +%F 2>/dev/null || date -v-1d +%F 2>/dev/null)"
fi
if [ -z "$DATE" ]; then
  dfx::log::error "cannot compute yesterday's date; pass --date"
  exit 2
fi
case "$DATE" in
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *) dfx::log::error "invalid --date '$DATE' (expected YYYY-MM-DD)"; exit 2 ;;
esac

LOG_DIR="${LOG_DIR:-${DFX_LOG_DIR:-${DFX_RUN_DIR:-$ROOT/run}/logs}}"
ARCHIVE_DIR="$LOG_DIR/old/$DATE"

# Serialize concurrent cron/manual invocations. A lock miss (no flock) degrades
# to unlocked, consistent with the rest of the pipeline; the archive-dir marker
# below is the idempotency guard in that case.
dfx::lock::acquire_unit "$ROOT" rotate rotate_logs || LOCK_RC=$?
case "${LOCK_RC:-0}" in
  8) dfx::log "another rotate is in progress; skipping"; exit 0 ;;
  3) dfx::log "no flock available; rotating without a lock" ;;
esac

if [ -e "$ARCHIVE_DIR" ]; then
  dfx::log "skip: $ARCHIVE_DIR already exists"
  exit 0
fi

collect_logs() {  # sets LOGS[] to non-empty top-level *.log files
  LOGS=()
  local f
  shopt -s nullglob
  for f in "$LOG_DIR"/*.log; do
    [ -f "$f" ] && [ -s "$f" ] && LOGS+=("$f")
  done
  shopt -u nullglob
}

collect_logs
if [ "$DRY_RUN" -eq 1 ]; then
  local_count=${#LOGS[@]}
  dfx::log "dry-run: would create $ARCHIVE_DIR and archive $local_count file(s)"
  for f in "${LOGS[@]}"; do
    dfx::log "  ${f##*/} -> old/$DATE/${f##*/}"
  done
  exit 0
fi

mkdir -p "$ARCHIVE_DIR" || { dfx::log::error "cannot create $ARCHIVE_DIR"; exit 2; }

# Re-collect after mkdir in case anything changed; the marker is now in place
# so a concurrent run that checks existence will back off.
collect_logs
moved=0
for f in "${LOGS[@]}"; do
  name="${f##*/}"
  if [ -e "$ARCHIVE_DIR/$name" ]; then
    dfx::log::warn "skip $name: already present in archive"
    continue
  fi
  if mv -f -- "$f" "$ARCHIVE_DIR/$name"; then
    : > "$f" || { dfx::log::error "cannot recreate $f"; exit 2; }
    moved=$((moved + 1))
  else
    dfx::log::error "cannot move $f"
  fi
done

dfx::log "rotate done date=$DATE archived=$moved dir=old/$DATE"
