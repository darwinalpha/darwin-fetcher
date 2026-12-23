#scripts/lib/common.sh
# common.sh - shared shell helpers for the darwin-fetcher three-tier pipeline.
#
# Tier layout (HANDOFF D12/D19):
#   fetch_batch.sh   - orchestration: loops units, runs wrappers in parallel
#   fetch_wrapper.sh - checkpoint decisions + writes, invokes the python CLI
#   darwin-fetch     - python: one collection task -> parquet + manifest + exit code
#
# Rules inherited from the shell discipline:
# - libraries never exit; they return non-zero or echo results
# - safe under `set -euo pipefail`
# - no trap installation; the caller owns signal handling

# Prevent double-sourcing.
if [ -n "${_DFX_COMMON_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_COMMON_LOADED=1

# Project root (this file lives at <root>/scripts/lib/common.sh).
# An externally preset DFX_PROJECT_DIR wins (used by tests and embeddings).
DFX_PROJECT_DIR="${DFX_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
export DFX_PROJECT_DIR

# Runtime scratch root. Logs go to $DFX_RUN_DIR/logs and every temporary test
# directory must go to $DFX_RUN_DIR/tmp (never the repository root or data/).
# An externally preset DFX_RUN_DIR wins, so tests get an isolated sandbox.
DFX_RUN_DIR="${DFX_RUN_DIR:-$DFX_PROJECT_DIR/run}"
DFX_RUN_TMP="${DFX_RUN_DIR}/tmp"
export DFX_RUN_DIR DFX_RUN_TMP

# Python interpreter used by the pipeline. Explicit DARWIN_FETCHER_PYTHON wins;
# otherwise prefer the project's own venv (derived from DFX_PROJECT_DIR, which
# is itself derived from this script's path) so a checkout works out of the box
# with no PATH/venv activation. Containers without a .venv fall back to the
# interpreter on PATH (where darwin-fetcher is installed globally).
if [ -n "${DARWIN_FETCHER_PYTHON:-}" ]; then
  DFX_PYTHON="$DARWIN_FETCHER_PYTHON"
elif [ -x "$DFX_PROJECT_DIR/.venv/bin/python" ]; then
  DFX_PYTHON="$DFX_PROJECT_DIR/.venv/bin/python"
elif [ -x "$DFX_PROJECT_DIR/.venv/Scripts/python.exe" ]; then
  DFX_PYTHON="$DFX_PROJECT_DIR/.venv/Scripts/python.exe"
else
  DFX_PYTHON="python"
fi

# Business-logging defaults. darwin-fetcher is application code, so it keeps a
# leveled log that is also persisted to disk (see dfx::log::init below).
DFX_LOG_COMPONENT="${DFX_LOG_COMPONENT:-darwin-fetcher}"
DFX_LOG_LEVEL="${DFX_LOG_LEVEL:-INFO}"

# How to invoke the fetch CLI. Override with DARWIN_FETCHER_BIN (e.g. a venv
# path or `uv run python -m darwin_fetcher.share.fetch`). Default resolves the
# installed console script, falling back to `python -m darwin_fetcher.share.fetch`.
if [ -z "${DARWIN_FETCHER_BIN:-}" ]; then
  if command -v darwin-fetch >/dev/null 2>&1; then
    DARWIN_FETCHER_BIN="darwin-fetch"
  else
    DARWIN_FETCHER_BIN="$DFX_PYTHON -m darwin_fetcher.share.fetch"
  fi
fi

# Interpreter wrapper for inline python (type metadata, calendar, symbols,
# manifest fields). When DARWIN_FETCHER_BIN wraps an environment manager
# (e.g. "python -m uv run darwin-fetch"), the inline interpreter must run in
# the same environment, so we reuse the BIN prefix and append `python`.
# An explicit DARWIN_FETCHER_PYTHON always wins.
dfx::py() {
  if [ -n "${DARWIN_FETCHER_PYTHON:-}" ]; then
    "$DFX_PYTHON" "$@"
    return
  fi
  local bin="${DARWIN_FETCHER_BIN:-}"
  local last="${bin##* }"
  if [ "$last" = "darwin-fetch" ] && [ "$bin" != "$last" ]; then
    local prefix="${bin% "$last"}"
    # shellcheck disable=SC2086  # prefix is an intentional word list
    $prefix python "$@"
  else
    "$DFX_PYTHON" "$@"
  fi
}

# Load orchestration paths from app config into the shell environment.
# Called once per batch/wrapper; wrappers inherit DFX_CONFIG_PATHS_LOADED from
# the batch, so there is no per-unit Python startup. Explicit exported knobs
# are preserved because the config's run/queue/locks/worker defaults are
# derived from DFX_RUN_DIR rather than from per-directory env placeholders.
dfx::config::load_paths() {
  [ -n "${DFX_CONFIG_PATHS_LOADED:-}" ] && return 0
  local root="${1:-$DFX_PROJECT_DIR}"
  local helper="$DFX_PROJECT_DIR/scripts/utils/dump_config.py"
  [ -f "$helper" ] || return 1

  local keep_event="${DFX_EVENT_QUEUE_DIR:-}"
  local keep_log="${DFX_LOG_DIR:-}"
  local keep_tmp="${DFX_RUN_TMP:-}"
  local keep_locks="${DFX_LOCK_DIR:-}"
  local keep_worker="${DFX_WORKER_DIR:-}"
  local keep_done="${DARWIN_FETCHER_DONE_DIR:-}"
  local keep_clean_done="${DARWIN_FETCHER_CLEAN_DONE_DIR:-}"
  local keep_select_done="${DARWIN_FETCHER_SELECT_DONE_DIR:-}"
  local keep_derive_done="${DARWIN_FETCHER_DERIVE_DONE_DIR:-}"
  local keep_clean_base="${CLEAN_BASE_DIR:-}"
  local keep_cache_base="${CACHE_BASE_DIR:-}"

  local exported
  exported="$(dfx::py "$helper" --export --root "$root" 2>/dev/null)" || return 1
  eval "$exported" || return 1

  [ -n "$keep_event" ] && DFX_EVENT_QUEUE_DIR="$keep_event"
  [ -n "$keep_log" ] && DFX_LOG_DIR="$keep_log"
  [ -n "$keep_tmp" ] && DFX_RUN_TMP="$keep_tmp"
  [ -n "$keep_locks" ] && DFX_LOCK_DIR="$keep_locks"
  [ -n "$keep_worker" ] && DFX_WORKER_DIR="$keep_worker"
  [ -n "$keep_done" ] && DFX_DONE_DIR="$keep_done"
  [ -n "$keep_clean_done" ] && DFX_CLEAN_DONE_DIR="$keep_clean_done"
  [ -n "$keep_select_done" ] && DFX_SELECT_DONE_DIR="$keep_select_done"
  [ -n "$keep_derive_done" ] && DFX_DERIVE_DONE_DIR="$keep_derive_done"
  [ -n "$keep_clean_base" ] && CLEAN_BASE_DIR="$keep_clean_base"
  [ -n "$keep_cache_base" ] && CACHE_BASE_DIR="$keep_cache_base"

  export DFX_DATA_DIR DFX_DONE_ROOT DFX_RUN_DIR DFX_LOG_DIR DFX_RUN_TMP
  export DFX_EVENT_QUEUE_DIR DFX_LOCK_DIR DFX_WORKER_DIR
  export DFX_FETCH_BASE_DIR DFX_DONE_DIR
  export DFX_CLEAN_BASE_DIR DFX_CLEAN_DONE_DIR
  export DFX_SELECT_BASE_DIR DFX_SELECT_DONE_DIR
  export DFX_CACHE_BASE_DIR DFX_DERIVE_DONE_DIR
  export CLEAN_BASE_DIR CACHE_BASE_DIR

  DFX_CONFIG_PATHS_LOADED=1
  export DFX_CONFIG_PATHS_LOADED
  return 0
}

# Normalise a POSIX/MSYS root to the spelling native Python understands.
# On Git Bash /tmp is a mount of the Windows temp dir, so a simple /x/ ->
# X:/ rewrite is not enough; cygpath handles both /tmp and /d/... forms.
dfx::path::native() {
  local path="$1"
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -w "$path" 2>/dev/null || printf '%s' "$path"
    return 0
  fi
  case "$path" in
    /[a-zA-Z]/*) printf '%s:%s' "${path:1:1}" "${path:2}" ;;
    *) printf '%s' "$path" ;;
  esac
}

# Git Bash POSIX form from a native Windows path (D:\x -> /d/x). Needed when a
# recorded argv is replayed: `cd "D:\x"` fails in bash, while cygpath converts
# both native and already-POSIX paths idempotently. Pure-shell fallback.
dfx::path::posix() {
  local path="$1"
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -u "$path" 2>/dev/null || printf '%s' "$path"
    return 0
  fi
  case "$path" in
    [A-Za-z]:[\\/]*) printf '/%s/%s' "${path:0:1}" "${path:3}" ;;
    *) printf '%s' "$path" ;;
  esac
}

dfx::path::relative() {
  local root="${1//\\//}" path="${2:-}"
  local r p
  root="${root%/}"
  r="${root,,}"
  p="${path//\\//}"
  p="${p,,}"
  case "$p" in
    /*|[a-z]:/*)
      if [ "$p" = "$r" ]; then
        printf '.\n'
        return 0
      fi
      if [[ "$p" == "$r"/* ]]; then
        local rel="${path:${#r}+1}"
        printf '%s\n' "${rel//\\//}"
        return 0
      fi
      ;;
  esac
  printf '%s\n' "$path"
}

# Join a possibly-absolute configured path to a project root. Config values
# exported by dump_config.py are absolute; hand-written legacy values are
# usually relative. Both spellings must resolve identically.
dfx::path::join() {
  case "${2:-}" in
    /*|[A-Za-z]:[\\/]*) printf '%s\n' "$2" ;;
    *) printf '%s/%s\n' "${1%/}" "$2" ;;
  esac
}

# Validate and resolve a --test DIR sandbox root (full isolation: data + run).
#
# Prints the absolute native path on success; prints an error to stderr and
# returns non-zero on failure. Rules:
#   - DIR must be given and must not overlap this project checkout (writing
#     the sandbox inside the project would defeat isolation);
#   - the sandbox is created on first use (data/ and run/ below it).
#
# Callers then set ROOT to the returned path and call dfx::test::export_env
# BEFORE dfx::config::load_paths so every path (data + run: logs, tmp, queue,
# locks, worker) lands under DIR.
dfx::test::root() {  # <dir>
  local dir="${1:-}"
  if [ -z "$dir" ]; then
    dfx::log::error "--test needs a directory, e.g. --test /tmp/test"
    return 2
  fi
  mkdir -p "$dir" 2>/dev/null || {
    dfx::log::error "--test: cannot create directory: $dir"
    return 2
  }
  dir="$(cd "$dir" && pwd)" || return 2
  dir="$(dfx::path::native "$dir")"
  # Refuse a sandbox inside the project checkout (production root or repo).
  local proj proj_posix dir_posix
  proj="$(dfx::path::native "${DFX_PROJECT_DIR:-}")"
  proj_posix="$(dfx::path::posix "$proj")"
  dir_posix="$(dfx::path::posix "$dir")"
  case "$dir_posix" in
    "$proj_posix"|"$proj_posix"/*)
      dfx::log::error "--test: refusing to use a directory inside the project root ($dir); pick a path outside ${DFX_PROJECT_DIR}"
      return 2
      ;;
  esac
  printf '%s\n' "$dir"
}

# Export the derived path env vars for a --test sandbox rooted at <dir>.
# Sets DFX_DATA_DIR + DFX_RUN_DIR and every path derived from them so the
# subsequent dfx::config::load_paths keeps them (it preserves pre-exported
# values). Must run AFTER common.sh is sourced and BEFORE load_paths.
dfx::test::export_env() {  # <dir>
  local dir="${1//\\//}"
  export DFX_TEST_SANDBOX_DIR="$dir"
  export DFX_DATA_DIR="$dir/data"
  export DFX_DONE_ROOT="$dir/data/done"
  export DFX_RUN_DIR="$dir/run"
  export DFX_RUN_TMP="$dir/run/tmp"
  export DFX_LOG_DIR="$dir/run/logs"
  export DFX_EVENT_QUEUE_DIR="$dir/run/queue/fetch-done"
  export DFX_LOCK_DIR="$dir/run/locks"
  export DFX_WORKER_DIR="$dir/run/worker"
  export DFX_FETCH_BASE_DIR="$dir/data/raw"
  export DFX_DONE_DIR="$dir/data/done/fetch"
  export DFX_CLEAN_BASE_DIR="$dir/data/clean"
  export DFX_CLEAN_DONE_DIR="$dir/data/done/clean"
  export DFX_SELECT_BASE_DIR="$dir/data/select"
  export DFX_SELECT_DONE_DIR="$dir/data/done/select"
  export DFX_CACHE_BASE_DIR="$dir/data/cache"
  export DFX_DERIVE_DONE_DIR="$dir/data/done/derive"
  export CLEAN_BASE_DIR="$dir/data/clean"
  export CACHE_BASE_DIR="$dir/data/cache"
  # A prior run's log-file pin must not leak into the sandbox sink.
  unset DFX_LOG_FILE DARWIN_SH_LOG_FILE DARWIN_SH_LOG_DIR 2>/dev/null || true
}

# Enter the project root so every relative path in the pipeline resolves from
# the same base (D26). Idempotent: repeated calls are a no-op. Only entry
# scripts call this -- libraries must never change the caller's cwd.
dfx::cd_root() {  # [root]  (default: resolved --root / DFX_PROJECT_DIR)
  local root="${1:-$DFX_PROJECT_DIR}"
  [ -d "$root" ] || return 1
  cd "$root" 2>/dev/null || return 1
  return 0
}

# UTC timestamp, ISO-8601 with second precision (portable across GNU/BSD date).
dfx::now_iso() {
  # Bash's printf time builtin: no fork (~45 ms here), same UTC format.
  # TZ=UTC0 keeps it UTC regardless of the caller's timezone.
  TZ=UTC0 printf '%(%Y-%m-%dT%H:%M:%SZ)T\n' -1
}

# ---------------------------------------------------------------------------
# Business logging.
#
# darwin-* libraries stay dependency-free on purpose, but darwin-fetcher is
# application code, so it keeps a *leveled* log that is also persisted to
# disk. We delegate to darwin-shell's `dsh::log` when it can be located and
# fall back to a plain stderr printf on a bare checkout, so the scripts stay
# runnable in isolation.
#
# Two invariants:
#   - stdout is NEVER written here. The machine-readable contract (e.g. the
#     wrapper's trailing WRAPPER_RESULT line) is stdout's only job.
#   - a log failure never changes control flow: the writers return 0.
# ---------------------------------------------------------------------------

# Locate darwin-shell's share directory (explicit DARWIN_SH_LIB_DIR wins; else
# the sibling checkout). Mirrors worker.sh's discovery so the two agree.
dfx::log::dsh_dir() {
  printf '%s\n' "$(dfx::dsh_dir)"
}

# Locate darwin-shell's share directory. Resolution order:
#   1. DARWIN_SH_LIB_DIR (explicit override, when it contains bootstrap.sh)
#   2. sibling checkout (../darwin-shell/src/darwin_shell/share) -- co-dev layout
#   3. installed darwin_shell wheel/venv, probed via the python interpreter
# The installed-layout fallback (3) lets the project run with all darwin-*
# dependencies coming from PyPI into .venv, with no sibling checkouts present.
# Shared by the log/cli/json adapters so they agree.
dfx::dsh_dir() {
  if [ -n "${DARWIN_SH_LIB_DIR:-}" ] && [ -f "$DARWIN_SH_LIB_DIR/bootstrap.sh" ]; then
    printf '%s\n' "$DARWIN_SH_LIB_DIR"
    return 0
  fi
  local candidate="${DFX_PROJECT_DIR:-.}/../darwin-shell/src/darwin_shell/share"
  if [ -f "$candidate/bootstrap.sh" ]; then
    printf '%s\n' "$candidate"
    return 0
  fi
  # Installed layout: check the project's own .venv first (derived from this
  # library's location, so it needs no env var and works from any cwd), then
  # fall back to asking the active interpreter where darwin_shell is installed.
  local root
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  for candidate in \
    "$root/.venv/Lib/site-packages/darwin_shell/share" \
    "$root/.venv/lib/site-packages/darwin_shell/share"
  do
    [ -f "$candidate/bootstrap.sh" ] && { printf '%s\n' "$candidate"; return 0; }
  done
  candidate="$(dfx::py -c 'import pathlib, darwin_shell; print((pathlib.Path(darwin_shell.__file__).resolve().parent / "share").as_posix())' 2>/dev/null)"
  [ -n "$candidate" ] && [ -f "$candidate/bootstrap.sh" ] || return 1
  printf '%s\n' "$candidate"
}

# Load named darwin-shell modules via its bootstrap. Idempotent; returns
# non-zero when darwin-shell is unavailable so callers can degrade.
# Usage: dfx::dsh::use <module>...
dfx::dsh::use() {
  local lib
  lib="$(dfx::dsh_dir)" || return 1
  export DARWIN_SH_LIB_DIR="$lib"
  export DARWIN_SH_TMPDIR="${DARWIN_SH_TMPDIR:-/tmp}"
  # shellcheck source=/dev/null
  . "$lib/bootstrap.sh" || return 1
  dsh::use "$@" >/dev/null 2>&1 || return 1
}

# ---------------------------------------------------------------------------
# Per-unit mutual exclusion (B8).
#
# Two batches -- cron plus a manual rerun -- can target the same unit at the
# same moment: without a lock both resolve the paths, both miss the checkpoint
# and both fetch, so the second write and the second checkpoint race. The
# mechanism belongs to darwin-shell (flock; the kernel drops it when the
# process exits, so a crash cannot strand a unit).
#
# Returns 0 acquired, 8 busy, 3 when locking is unavailable (no flock) -- the
# caller then degrades to the old unlocked behaviour instead of failing work.
dfx::lock::acquire_unit() {  # <root> <stage> <name>
  local root="$1" stage="$2" name="$3"
  # Test seam: tests cannot rely on flock being present (Git Bash lacks it),
  # so the busy path is exercised with a stub command, like notify's curl stub.
  if [ -n "${DFX_LOCK_ACQUIRE:-}" ]; then
    # Word list on purpose: tests pass a stub plus its own arguments.
    $DFX_LOCK_ACQUIRE "$name" >/dev/null 2>&1
    local stub_rc=$?
    [ "$stub_rc" -eq 0 ] && return 0
    [ "$stub_rc" -eq 7 ] && return 8      # busy, in this project's vocabulary
    return 3
  fi
  if ! declare -F dsh::lock::acquire >/dev/null 2>&1; then
    dfx::dsh::use lock >/dev/null 2>&1 || return 3
  fi
  local rc=0
  local lock_root="${DFX_LOCK_DIR:-${DFX_RUN_DIR:-$root/run}/locks}"
  dsh::lock::acquire "$name" --dir "$lock_root/$stage" >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0) return 0 ;;
    7) return 8 ;;                        # DSH_RC_LOCK_BUSY -> our EXIT_LOCKED
    *) return 3 ;;                        # no flock / unwritable lock dir
  esac
}

# ---------------------------------------------------------------------------
# Declarative CLI helper (dfx::cli) -- the shared template every stage script
# used to hand-copy: help interception, run, unknown-argument rejection, and
# flag folding. Scripts declare options with dfx::cli::flag/value (thin
# wrappers over dsh::cli) and call dfx::cli::finish.
# ---------------------------------------------------------------------------

# Initialize a spec. Usage: dfx::cli::begin <spec-name>
#
# Global options shared by every entry script live here rather than in
# darwin-shell's generic cli.sh (which owns no business/convenience flags):
#   --root DIR   project root (defaults to the script-derived DFX_PROJECT_DIR)
#   --test DIR   isolated sandbox (mutually exclusive with --root; redirects
#                data + logs + queue + locks + worker)
#   --debug      enable DEBUG log level for both shell and Python sinks
# Resolution happens in dfx::cli::finish, so scripts need no boilerplate.
dfx::cli::begin() {
  dfx::dsh::use cli >/dev/null || return 1
  dsh::cli::spec "$1"
  ROOT="${ROOT:-}"
  TEST_DIR="${TEST_DIR:-}"
  DEBUG_FLAG=""
  dsh::cli::value "$1" root --into ROOT --help 'Project root'
  dsh::cli::value "$1" test --into TEST_DIR --help 'Isolated sandbox root (full data+run isolation; mutually exclusive with --root)'
  dsh::cli::flag  "$1" debug --into DEBUG_FLAG --help 'Enable DEBUG log level'
}

# Declare a value / flag option on the current spec.
dfx::cli::value() { dsh::cli::value "$@"; }
dfx::cli::flag()  { dsh::cli::flag "$@"; }
dfx::cli::mutex() { dsh::cli::mutex "$@"; }

# Register shared convenience options by name. Usage:
#   dfx::cli::common <spec> <option>...
# Each option is declared once here with its canonical target variable and help
# text; a script opts in only to the options it actually implements.
dfx::cli::common() {
  local spec="$1"; shift
  local name
  for name in "$@"; do
    case "$name" in
      jobs)                 dsh::cli::value "$spec" jobs --into JOBS --help 'Parallelism (meaning depends on the script)' ;;
      limit)                dsh::cli::value "$spec" limit --into LIMIT --help 'Unit cap' ;;
      no-worker)            dsh::cli::flag  "$spec" no-worker --into NO_WORKER_FLAG --help 'Disable the resident python worker' ;;
      worker-handler)       dsh::cli::value "$spec" worker-handler --into WORKER_HANDLER --help 'Worker handler module:function' ;;
      worker-max-units)     dsh::cli::value "$spec" worker-max-units --into WORKER_MAX_UNITS --help 'Recycle worker after N requests' ;;
      worker-max-age)       dsh::cli::value "$spec" worker-max-age --into WORKER_MAX_AGE --help 'Recycle worker after S seconds' ;;
      all)                  dsh::cli::flag  "$spec" all --into ALL_FLAG --help 'Ignore freshness' ;;
      overwrite)            dsh::cli::flag  "$spec" overwrite --into OVERWRITE_FLAG --help 'Force re-run / clear checkpoints' ;;
      dry-run)              dsh::cli::flag  "$spec" dry-run --into DRY_RUN_FLAG --help 'No writes' ;;
      csv)                  dsh::cli::flag  "$spec" csv --into CSV_FLAG --help 'Write CSV alongside parquet' ;;
      print-tasks)          dsh::cli::flag  "$spec" print-tasks --into PRINT_TASKS_FLAG --help 'Print task rows and exit' ;;
      check)                dsh::cli::flag  "$spec" check --into CHECK_FLAG --help 'Print diff set only' ;;
      notify)               dsh::cli::flag  "$spec" notify --into NOTIFY_FLAG --help 'Send WeCom notification' ;;
      no-equivalence-check) dsh::cli::flag  "$spec" no-equivalence-check --into NO_EQUIV_FLAG --help 'Skip result comparison (always rewrite)' ;;
      *) dfx::log::error "dfx::cli::common: unknown shared option: $name"; return 2 ;;
    esac
  done
}

# Resolve --test / --root once for every entry script. Must run AFTER parsing
# and BEFORE dfx::config::load_paths so sandbox paths are preserved.
dfx::cli::setup_root() {  # [usage_fn]
  local usage_fn="${1:-}"
  if [ -n "$TEST_DIR" ] && [ -n "$ROOT" ]; then
    dfx::log::error "--test and --root are mutually exclusive"
    [ -n "$usage_fn" ] && "$usage_fn"
    return 2
  fi
  if [ -n "$TEST_DIR" ]; then
    TEST_DIR="$(dfx::test::root "$TEST_DIR")" || return 2
    ROOT="$TEST_DIR"
    dfx::test::export_env "$TEST_DIR"
  else
    ROOT="$(cd "${ROOT:-$DFX_PROJECT_DIR}" && pwd)" || return 2
  fi
  # Git Bash hands /d/... paths to Windows Python, which reads them as D:\d\....
  ROOT="$(dfx::path::native "$ROOT")"
  export ROOT TEST_DIR
  return 0
}

# Run the spec and fold results. Usage:
#   dfx::cli::finish <spec> <usage_fn> -- "$@"
#
# - -h/--help is intercepted first -> usage_fn with exit 0 (dsh::cli uses 2).
# - unknown args land in DSH_CLI_REMAINING and are rejected (a typo must never
#   degrade into an unfiltered full run).
# - dsh::cli::flag writes the literal `true`; every <NAME>_FLAG set to `true`
#   is folded into its integer namesake (CSV_FLAG -> CSV=1) automatically.
#   The legacy [FLAG_VAR...] list before `--` is still accepted and ignored.
# - global --root/--test are resolved here, and --debug raises DFX_LOG_LEVEL.
dfx::cli::finish() {
  local spec="$1" usage_fn="$2"; shift 2
  while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done
  [ "$#" -gt 0 ] && [ "$1" = "--" ] && shift

  local arg cli_rc
  for arg in "$@"; do
    case "$arg" in
      # Help is a terminal outcome: returning 0 let the caller keep going and
      # fall into a usage-error path (`--help` exited 2 in every script).
      -h|--help) "$usage_fn"; exit 0 ;;
    esac
  done

  dsh::cli::run "$spec" "$@"
  cli_rc=$?
  if [ "$cli_rc" -ne 0 ]; then
    [ "$cli_rc" -eq "${DSH_RC_USAGE:-2}" ] && "$usage_fn"
    return "$cli_rc"
  fi
  if [ "${#DSH_CLI_REMAINING[@]}" -gt 0 ]; then
    dfx::log::error "unknown argument: ${DSH_CLI_REMAINING[0]}"
    "$usage_fn"
    return 2
  fi

  local flag_var target
  for flag_var in $(compgen -v); do
    [[ "$flag_var" == *_FLAG ]] || continue
    [ "${!flag_var:-}" = true ] || continue
    target="${flag_var%_FLAG}"
    printf -v "$target" '%s' 1
  done
  dfx::cli::setup_root "$usage_fn" || return 2
  # --debug raises the level for both the shell sink (dfx::log::init) and the
  # Python sink (logconfig), which both read DFX_LOG_LEVEL.
  if [ "${DEBUG_FLAG:-}" = "true" ]; then
    DFX_LOG_LEVEL=DEBUG
    export DFX_LOG_LEVEL
  fi
  return 0
}

# Load darwin-shell's log module. Safe to call repeatedly; returns non-zero
# when darwin-shell is unavailable (the caller then uses the printf fallback).
dfx::log::load_dsh() {
  declare -F dsh::log::info >/dev/null 2>&1 && return 0
  dfx::dsh::use log || return 1
  declare -F dsh::log::info >/dev/null 2>&1
}

# Configure business logging. Idempotent; call once per entry script.
# Precedence for the sink: DFX_LOG_FILE (explicit path) >
# DARWIN_SH_LOG_FILE / DARWIN_SH_LOG_DIR (caller-chosen) >
# $DFX_RUN_DIR/logs/<name> (default <project>/run/logs). --root is kept for
# callers that still pass it; it is only a fallback when DFX_RUN_DIR is unset.
# The file is created lazily on the first emitted line, so --print-tasks and
# other pure/no-op paths stay filesystem-free.
#
# Usage: dfx::log::init [--root DIR] [--name NAME] [--level L] [--stderr-only]
dfx::log::init() {
  local root="." name="${DFX_LOG_COMPONENT:-darwin-fetcher}"
  local level="${DFX_LOG_LEVEL:-INFO}" stderr_only=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --root) root="${2:-.}"; shift 2 ;;
      --name) name="${2:-$name}"; shift 2 ;;
      --level) level="${2:-$level}"; shift 2 ;;
      --stderr-only) stderr_only=1; shift ;;
      *) shift ;;
    esac
  done

  DFX_LOG_COMPONENT="$name"
  DFX_LOG_LEVEL="$level"
  export DFX_LOG_COMPONENT DFX_LOG_LEVEL
  export DARWIN_SH_LOG_NAME="$name"

  if [ "$stderr_only" -eq 1 ]; then
    export DARWIN_SH_LOG_FILE=""
    export DARWIN_SH_LOG_DIR=""
  elif [ -n "${DFX_LOG_FILE:-}" ]; then
    export DARWIN_SH_LOG_FILE="$DFX_LOG_FILE"
  elif [ -z "${DARWIN_SH_LOG_FILE:-}" ] && [ -z "${DARWIN_SH_LOG_DIR:-}" ]; then
    local log_root="${DFX_LOG_DIR:-${DFX_RUN_DIR:-$root/run}/logs}"
    export DARWIN_SH_LOG_FILE="$log_root/$name.log"
  fi
  DFX_LOG_FILE="${DARWIN_SH_LOG_FILE:-}"
  export DFX_LOG_FILE

  dfx::log::load_dsh >/dev/null 2>&1 || return 1
  dsh::log::configure --name "$name" --level "$level" >/dev/null 2>&1 || return 1
  # Visible proof that --debug (or DFX_LOG_LEVEL=DEBUG) took effect; silent at INFO.
  dfx::log::debug "logging initialized (component=$name level=$level)"
  return 0
}

# Emit one line at <LEVEL>. Delegates to dsh::log when available, otherwise
# prints a timestamped, leveled line to stderr. Never touches stdout.
dfx::log::_emit() {
  local lvl="$1"; shift
  if dfx::log::load_dsh >/dev/null 2>&1; then
    case "$lvl" in
      DEBUG) dsh::log::debug "$@" ;;
      INFO) dsh::log::info "$@" ;;
      WARNING) dsh::log::warn "$@" ;;
      ERROR) dsh::log::error "$@" ;;
    esac
    return 0
  fi
  printf '[%s] [%s] %s\n' "$(dfx::now_iso)" "$lvl" "$*" >&2
}

dfx::log::debug() { dfx::log::_emit DEBUG "$@"; }
dfx::log::info() { dfx::log::_emit INFO "$@"; }
dfx::log::warn() { dfx::log::_emit WARNING "$@"; }
dfx::log::error() { dfx::log::_emit ERROR "$@"; }

# Backwards-compatible default: an unqualified dfx::log is an info line.
dfx::log() { dfx::log::info "$@"; }

dfx::die() {
  dfx::log::error "$*"
  return 1
}

# Load $DFX_PROJECT_DIR/.env into the environment (parity with old-fetch).
# Existing environment variables always win; comments, blank lines and the
# `export ` prefix are ignored; surrounding quotes on values are stripped.
dfx::load_env_file() {
  local env_file="$DFX_PROJECT_DIR/.env"
  [ -f "$env_file" ] || return 0
  local line key value
  while IFS= read -r line || [ -n "$line" ]; do
    # Plain globs and parameter expansion only: this runs on every wrapper
    # start, and `printf | awk` per key cost ~75 ms on Git Bash (8 keys =
    # ~0.6 s of a ~2.9 s unit).
    case "$line" in
      ''|'#'*) continue ;;
    esac
    case "$line" in
      *=*) ;;
      *) continue ;;
    esac
    line="${line#export }"
    key="${line%%=*}"
    value="${line#*=}"
    # Trim surrounding blanks (what the old awk pass did) and the CR of a
    # CRLF file, which would otherwise end up inside the value.
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${value%$'\r'}"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    if [ -n "$key" ] && [ -z "${!key:-}" ]; then
      export "$key=$value"
    fi
  done <"$env_file"
}
dfx::load_env_file
