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

# Python interpreter used by the pipeline. Override with DARWIN_FETCHER_PYTHON.
DFX_PYTHON="${DARWIN_FETCHER_PYTHON:-python}"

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

# UTC timestamp, ISO-8601 with second precision (portable across GNU/BSD date).
dfx::now_iso() {
  date -u +"%Y-%m-%dT%H:%M:%SZ"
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

# Locate darwin-shell's share directory. DARWIN_SH_LIB_DIR wins; else the
# sibling checkout. Shared by the log/cli/json adapters so they agree.
dfx::dsh_dir() {
  if [ -n "${DARWIN_SH_LIB_DIR:-}" ] && [ -f "$DARWIN_SH_LIB_DIR/bootstrap.sh" ]; then
    printf '%s\n' "$DARWIN_SH_LIB_DIR"
    return 0
  fi
  local candidate="${DFX_PROJECT_DIR:-.}/../darwin-shell/src/darwin_shell/share"
  [ -f "$candidate/bootstrap.sh" ] || return 1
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

# Load darwin-shell's log module. Safe to call repeatedly; returns non-zero
# when darwin-shell is unavailable (the caller then uses the printf fallback).
dfx::log::load_dsh() {
  declare -F dsh::log::info >/dev/null 2>&1 && return 0
  local lib
  lib="$(dfx::log::dsh_dir)" || return 1
  export DARWIN_SH_LIB_DIR="$lib"
  export DARWIN_SH_TMPDIR="${DARWIN_SH_TMPDIR:-/tmp}"
  # shellcheck source=/dev/null
  . "$lib/bootstrap.sh" || return 1
  dsh::use log >/dev/null 2>&1 || return 1
  declare -F dsh::log::info >/dev/null 2>&1
}

# Configure business logging. Idempotent; call once per entry script after the
# data root is known. Precedence for the sink: DFX_LOG_FILE (explicit path) >
# DARWIN_SH_LOG_FILE / DARWIN_SH_LOG_DIR (caller-chosen) > $ROOT/logs/<name>.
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
    export DARWIN_SH_LOG_FILE="$root/logs/$name.log"
  fi
  DFX_LOG_FILE="${DARWIN_SH_LOG_FILE:-}"
  export DFX_LOG_FILE

  dfx::log::load_dsh >/dev/null 2>&1 || return 1
  dsh::log::configure --name "$name" --level "$level" >/dev/null 2>&1 || return 1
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
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[[:space:]]*$ ]] && continue
    line="${line#export }"
    key="${line%%=*}"
    value="${line#*=}"
    key="$(printf '%s' "$key" | awk '{$1=$1;print}')"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    if [ -n "$key" ] && [ -z "${!key:-}" ]; then
      export "$key=$value"
    fi
  done <"$env_file"
}
dfx::load_env_file
