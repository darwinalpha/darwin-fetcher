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

# Locate darwin-shell's share directory (delegates to common.sh).
dfx::worker::dsh_lib_dir() {
  dfx::dsh_dir
}

# Load darwin-shell core/file/process modules. Safe to call repeatedly.
dfx::worker::load_dsh() {
  if declare -F dsh::process::parallel >/dev/null 2>&1; then
    return 0
  fi
  dfx::dsh::use core file process || {
    dfx::log::error "darwin-shell not found; set DARWIN_SH_LIB_DIR"
    return 1
  }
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

# ---------------------------------------------------------------------------
# Resident worker helpers (shared across fetch / clean / select / derive).
# ---------------------------------------------------------------------------

# Convert a POSIX path to native Windows form (delegates to common.sh).
dfx::worker::native_path() {  # <path>
  dfx::path::native "$1"
}

# Start a stage resident worker and export DFX_WORKER_DIR / DFX_WORKER_NAME.
# Usage: dfx::worker::start_stage <name> <dir> <handler> [max_units] [max_age] [on_exit] [fail_codes] [max_consecutive_failures]
# Returns 0 on start (or when already disabled), 1 on failure (caller falls back).
#
# Failure codes are owned by the server (--fail-codes), not by each handler's
# response prefix. 0/5/6 (OK/SKIP/EXISTS) and the legacy 8 are normal business
# outcomes; 1/2/3/4/7/130 are real failures and count toward the breaker.
# Stateful workers (on_exit non-empty, i.e. fetch with SDK login state) default
# to --max-consecutive-failures 5 so a wedged session recycles; stateless stage
# workers (clean/select/derive, on_exit empty) default to 0 (no breaker) so a
# run of bad input files cannot kill the resident worker for the whole batch.
dfx::worker::start_stage() {
  local name="$1" dir="$2" handler="$3"
  local max_units="${4:-500}" max_age="${5:-1800}" on_exit="${6:-}"
  local fail_codes="${7:-1,2,3,4,7,130}"
  local max_consec="${8:-}"
  if [ -z "$max_consec" ] && [ -n "$on_exit" ]; then
    max_consec=5
  fi
  dfx::dsh::use worker >/dev/null 2>&1 || return 1
  local py="${DARWIN_FETCHER_PYTHON:-$DFX_PYTHON}"
  local cmd="$py -m darwin_shell.worker_server --handler $handler"
  if [ -n "$max_consec" ] && [ "$max_consec" != "0" ]; then
    cmd="$cmd --max-consecutive-failures $max_consec"
  fi
  [ -n "$fail_codes" ] && cmd="$cmd --fail-codes $fail_codes"
  [ -n "$on_exit" ] && cmd="$cmd --on-exit $on_exit"
  if dsh::worker::start "$name" --dir "$dir" --cmd "$cmd" \
      --max-units "$max_units" --max-age "$max_age"; then
    export DFX_WORKER_DIR="$dir" DFX_WORKER_NAME="$name"
    return 0
  fi
  unset DFX_WORKER_DIR DFX_WORKER_NAME
  return 1
}

# Stop the resident worker if DFX_WORKER_NAME/DFX_WORKER_DIR are set.
dfx::worker::stop_stage() {
  [ -n "${DFX_WORKER_NAME:-}" ] && [ -n "${DFX_WORKER_DIR:-}" ] || return 0
  dfx::dsh::use worker >/dev/null 2>&1 || return 0
  dsh::worker::stop "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR" >/dev/null 2>&1 || true
  unset DFX_WORKER_DIR DFX_WORKER_NAME
}

# Send a stage request ("clean|...", "select|...", "derive|...") and unpack the
# response into <rc_var> and <out_var>.
# Response format: <code>\t<stdout_line>  -- the server owns failure semantics
# via --fail-codes; there is no FAIL prefix to strip on the client side.
# Returns 0 when the worker answered with a valid integer code, non-zero
# otherwise (caller falls back to one-shot invocation).
dfx::worker::stage_request() {  # <payload> <timeout> <rc_var> <out_var>
  local payload="$1" timeout="${2:-900}" rc_var="$3" out_var="$4"
  [ -n "${DFX_WORKER_DIR:-}" ] && [ -n "${DFX_WORKER_NAME:-}" ] || return 1
  dfx::dsh::use worker >/dev/null 2>&1 || return 1
  if ! dsh::worker::alive "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR"; then
    dfx::log::warn "WORKER ${DFX_WORKER_NAME}: not alive in ${DFX_WORKER_DIR}"
    return 1
  fi
  local raw="" req_rc=0
  dsh::worker::request "$DFX_WORKER_NAME" --dir "$DFX_WORKER_DIR" \
    --payload "$payload" --timeout "$timeout" --into raw || req_rc=$?
  if [ "$req_rc" -ne 0 ]; then
    dfx::log::warn "WORKER ${DFX_WORKER_NAME}: request rc=$req_rc"
    return 1
  fi
  if [ -z "$raw" ]; then
    dfx::log::warn "WORKER ${DFX_WORKER_NAME}: empty response"
    return 1
  fi
  local code="${raw%%$'\t'*}"
  local rest=""
  if [ "$raw" != "$code" ]; then
    rest="${raw#*$'\t'}"
  fi
  case "$code" in
    ''|*[!0-9]*)
      dfx::log::warn "WORKER ${DFX_WORKER_NAME}: invalid response code=$code"
      return 1
      ;;
  esac
  printf -v "$rc_var" '%s' "$code"
  printf -v "$out_var" '%s' "$rest"
  return 0
}
