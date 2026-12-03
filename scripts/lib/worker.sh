#scripts/lib/worker.sh
# worker.sh - unified bounded-concurrency executor for the pipeline tiers.
#
# D24: all tiers run units through dfx::worker::run, a thin adapter over
# darwin-shell's dsh::process::parallel. Fetch groups call it with max=1 to
# preserve per-source serialisation (rate_limit.interval is process-local);
# future clean groups can call the same function with max=N.
#
# The adapter owns three portability fixes validated on MSYS/Git Bash:
#   1. DARWIN_SH_TMPDIR=/tmp so darwin-shell's internal `rm -rf` gets a POSIX
#      path (a Windows mixed path triggers the host safe-delete hook).
#   2. The caller declares an associative array before --into; nameref
#      assignment into an undeclared name fails silently.
#   3. dsh::process::parallel is called directly (not via command
#      substitution), so --into statistics survive in the caller's scope.

# Prevent double-sourcing.
if [ -n "${_DFX_WORKER_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_WORKER_LOADED=1

# Locate darwin-shell's share directory. An explicit DARWIN_SH_LIB_DIR wins;
# otherwise derive it from the sibling checkout (DFX_PROJECT_DIR/../darwin-shell).
dfx::worker::dsh_lib_dir() {
  if [ -n "${DARWIN_SH_LIB_DIR:-}" ] && [ -f "$DARWIN_SH_LIB_DIR/bootstrap.sh" ]; then
    printf '%s\n' "$DARWIN_SH_LIB_DIR"
    return 0
  fi
  local candidate="${DFX_PROJECT_DIR:-.}/../darwin-shell/src/darwin_shell/share"
  if [ -f "$candidate/bootstrap.sh" ]; then
    printf '%s\n' "$candidate"
    return 0
  fi
  return 1
}

# Load darwin-shell core/file/process modules. Safe to call repeatedly.
dfx::worker::load_dsh() {
  if declare -F dsh::process::parallel >/dev/null 2>&1; then
    return 0
  fi
  local lib
  lib="$(dfx::worker::dsh_lib_dir)" || {
    dfx::log::error "darwin-shell not found; set DARWIN_SH_LIB_DIR"
    return 1
  }
  export DARWIN_SH_LIB_DIR="$lib"
  export DARWIN_SH_TMPDIR="${DARWIN_SH_TMPDIR:-/tmp}"
  # shellcheck source=/dev/null
  . "$lib/bootstrap.sh"
  dsh::use core file process
  declare -F dsh::process::parallel >/dev/null 2>&1
}

# Execute a flat task list with bounded concurrency.
#
# Usage: dfx::worker::run <tasks_file> <handler_fn> <max_parallel> \
#            <stats_array_name> [skip_codes]
#
# <handler_fn> is invoked as: handler <task_id> <task_line>. Its exit code is
# classified by darwin-shell (codes in <skip_codes> count as skip, not fail).
# Statistics are returned via the named associative array:
#   total / ok / skip / fail
# Returns 0 when no task failed, non-zero otherwise (no fail-fast: max-failures
# is intentionally left at 0 so one flaky source cannot abort the whole batch).
dfx::worker::run() {
  local tasks_file="$1" handler="$2" max_parallel="$3" stats_name="$4"
  local skip_codes="${5:-}"
  dfx::worker::load_dsh || return 3

  local -a opts=(--tasks "$tasks_file" --handler "$handler" \
    --max-parallel "$max_parallel" --into "$stats_name")
  [ -n "$skip_codes" ] && opts+=(--skip-codes "$skip_codes")

  # The caller must declare the stats array (nameref needs an existing name).
  local -n _dfx_worker_stats_ref="$stats_name"
  _dfx_worker_stats_ref=([total]=0 [ok]=0 [skip]=0 [fail]=0)

  # Direct call, no command substitution; stdout/stderr pass through to the
  # caller so wrapper WRAPPER_RESULT lines stay visible in the batch log.
  dsh::process::parallel "${opts[@]}"
}
