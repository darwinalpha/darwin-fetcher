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

dfx::log() {
  printf '[%s] %s\n' "$(dfx::now_iso)" "$*" >&2
}

dfx::die() {
  dfx::log "ERROR: $*"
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
