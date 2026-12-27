#scripts/lib/done.sh
# done.sh - the fetch-stage checkpoint contract (done-contract.md, D19).
#
# The wrapper tier OWNS checkpoint decisions and writes. Every record is a
# pure function of (exit code, manifest): fetch facts in the done record are
# rebuilt from raw/manifest; wrapper-only fields (cmd, invocation timestamps)
# cannot be recovered from a manifest and are marked as rebuild context.
#
# Layout (storage.done_dir defaults to data/done/fetch):
#   data/done/fetch/{source}/{type}/{date_key}/{prefix}{filename}.json
# where date_key is the rendered raw path_dir's last segment
# ({date_c} for daily/single/meta, {start}_{end} for hist) and filename is
# the raw file stem. Exactly one prefix per unit, mutually exclusive:
#   done.  success with rows > 0      (exit 0)
#   empty. success with rows == 0     (exit 0)
#   skip.  permanently skipped        (exit 5)
#   fail.  retryable failure          (exit 1/2/3/4/7 and unknown)
# Exit 130 (interrupted) writes nothing. Exit 6 is resolved by the caller
# (idempotent done. backfill after verifying the manifest).
#
# Terminal-vs-retriable (D22 + retry budget): done./skip. are always terminal.
# fail. and empty. share one cumulative per-unit attempt budget of
# DFX_DONE_MAX_ATTEMPTS (default 3) across all days -- attempts is carried in
# the checkpoint record across mutually exclusive replacements, so alternating
# fail/empty or waiting for a new UTC day cannot bypass the cap. Once the
# budget is exhausted the unit is terminal permanently (the record keeps its
# fail./empty. prefix for diagnosis); an explicit --overwrite resets the
# budget. empty. is also terminal from the next UTC day on (D22).
DFX_DONE_MAX_ATTEMPTS="${DFX_DONE_MAX_ATTEMPTS:-3}"
export DFX_DONE_MAX_ATTEMPTS

# Guard against double-sourcing.
if [ -n "${_DFX_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_DONE_LOADED=1

DFX_DONE_DIR="${DARWIN_FETCHER_DONE_DIR:-${DFX_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/fetch}}"
export DFX_DONE_DIR

# Field boundary:
#   manifest (python-owned) = fetch facts only: params, rows, columns,
#     data_hash, status, exit_code, timestamps. No path, no wrapper args.
#   done record (wrapper-owned) = batch snapshot: data_path/manifest_path,
#     data_hash snapshot, cmd argv, plus projected fetch facts.
# Both files live beside their counterparts, so moving the data tree does not
# invalidate the manifest.

# Load darwin-shell's json module. jq is a hard dependency of both dsh::json
# and the checkpoint writers; it is resolved from PATH (Git Bash /usr/bin/jq),
# with DARWIN_SH_TOOL_JQ as an explicit override for tests/special hosts.
# There is no python fallback: installing jq is a documented prerequisite.
# Git Bash spells a Windows drive as /d/... while the project root is usually
# D:/...; compare the two forms when relativising a path for the record.
# Written with parameter expansion only: each fork here costs ~40 ms and this
# runs three times per unit.
# Git Bash path form -> Windows form (/d/a/b -> D:/a/b), no fork. Needed
# whenever a path travels inside a string (a worker payload is NOT subject to
# MSYS argument translation, so "/tmp/x" would reach Windows python as C:/tmp/x).
dfx::done::native_path_into() {  # <out-var> <path>
  local __out="$1" v="$2" d
  if [ "${#v}" -gt 2 ] && [ "${v:0:1}" = "/" ] && [ "${v:2:1}" = "/" ]; then
    d="${v:1:1}"
    case "$d" in [a-z]) d="${d^}" ;; esac
    printf -v "$__out" '%s:/%s' "$d" "${v:3}"
    return
  fi
  printf -v "$__out" '%s' "$v"
}

_dfx_done_rel_into() {  # <out-var> <value> <project>
  local __out="$1" v="$2" p="$3" vn pn d
  if [ -z "$p" ]; then
    printf -v "$__out" '%s' "$v"
    return
  fi
  vn="$v"
  if [ "${#vn}" -gt 2 ] && [ "${vn:0:1}" = "/" ] && [ "${vn:2:1}" = "/" ]; then
    d="${vn:1:1}"; case "$d" in [a-z]) d="${d^}" ;; esac
    vn="$d:/${vn:3}"
  fi
  pn="$p"
  if [ "${#pn}" -gt 2 ] && [ "${pn:0:1}" = "/" ] && [ "${pn:2:1}" = "/" ]; then
    d="${pn:1:1}"; case "$d" in [a-z]) d="${d^}" ;; esac
    pn="$d:/${pn:3}"
  fi
  case "$vn" in
    "$pn"/*)
      local trimmed="${vn#"$pn"/}"
      # An empty relative path (value == project root + trailing slash) must
      # stay usable: jq's split("\u0000")[:-1] drops a trailing empty element,
      # which would leave the preceding flag (e.g. --root) dangling in cmd.
      [ -n "$trimmed" ] || trimmed="."
      printf -v "$__out" '%s' "$trimmed"
      ;;
    *) printf -v "$__out" '%s' "$v" ;;
  esac
}

dfx::done::jq_bin() {
  if [ -n "${DARWIN_SH_TOOL_JQ:-}" ]; then
    printf '%s' "$DARWIN_SH_TOOL_JQ"
    return 0
  fi
  printf 'jq'
}

dfx::done::load_json() {
  declare -F dsh::json::get >/dev/null 2>&1 && return 0
  local lib
  if [ -n "${DARWIN_SH_LIB_DIR:-}" ] && [ -f "$DARWIN_SH_LIB_DIR/bootstrap.sh" ]; then
    lib="$DARWIN_SH_LIB_DIR"
  else
    # Reuse the shared locator: explicit override -> sibling checkout ->
    # installed darwin_shell wheel in .venv (no sibling required).
    lib="$(dfx::dsh_dir)" || return 1
  fi
  export DARWIN_SH_LIB_DIR="$lib"
  # shellcheck source=/dev/null
  . "$lib/bootstrap.sh" || return 1
  dsh::use json >/dev/null 2>&1 || return 1
  declare -F dsh::json::get >/dev/null 2>&1
}

# Checkpoint coordinates for one unit. Echoes the unit directory:
#   <root>/<done_dir>/<source>/<type>/<date_key>
# The record file inside is {prefix}{filename}.json where filename is the
# raw file stem (kept separate so callers can echo the exact record name).
dfx::done::base_path() {
  # $1=root $2=source $3=type $4=date_key
  # dump_config.py exports native Windows paths with backslashes. Normalize to
  # forward slashes here so every checkpoint path handed to `rm -f` is a clean
  # single-drive path -- mixed Windows paths trip host deletion guards
  # ("embedded drive prefix"), which otherwise silently leaves stale records.
  local base
  base="$(dfx::path::join "$1" "$DFX_DONE_DIR")/$2/$3/$4"
  printf '%s' "${base//\\//}"
}

# ---- --run: replay a done record's original wrapper invocation ------------
# Rebuild a wrapper's argv from the `cmd` array stored in a done record. Each
# *_wrapper.sh strips --run before CLI parsing, then re-enters with these args.
#
# Rules:
#   - argv[0] (the script path) is dropped: the caller keeps control of which
#     wrapper runs, and relative script paths may be stale after a repo move.
#   - --root is never stored in cmd (portable snapshots); the --run caller
#     re-injects its own --root via EXTRA, so no substitution is needed here.
#   - --overwrite is appended so the replay really re-runs the unit instead of
#     hitting the checkpoint gate and exiting 6 (idempotent if already there).
#   - the record path may be cwd-relative while --root differs, so make it
#     absolute before reading.
#
# Echoes argv one element per line (no CLI arg contains a newline).
# Returns 1 when no usable cmd is stored.
dfx::done::replay_args() {  # <done-file> [root] [script-name]
  local record="$1" root="${2:-}" want_script="${3:-}" jq cmd_count i arg prev script
  case "$record" in
    /*|[A-Za-z]:[\\/]*) : ;;
    *)
      if [ -n "$root" ] && [ -f "$(dfx::path::posix "$root")/$record" ]; then
        record="$(dfx::path::posix "$root")/$record"
      else
        record="$(cd "$(dirname "$record")" && pwd)/$(basename "$record")"
      fi
      ;;
  esac
  [ -f "$record" ] || return 1
  dfx::done::load_json || return 1
  jq="$(dfx::done::jq_bin)"
  cmd_count="$("$jq" '(.cmd // []) | length' "$record" 2>/dev/null)" || return 1
  case "$cmd_count" in ''|*[!0-9]*) return 1 ;; esac
  [ "$cmd_count" -gt 1 ] || return 1
  if [ -n "$want_script" ]; then
    script="$("$jq" -r '(.cmd // [])[0] // ""' "$record" 2>/dev/null)"
    case "${script##*/}" in
      "$want_script") : ;;
      *) return 1 ;;
    esac
  fi
  prev=""
  for ((i = 1; i < cmd_count; i++)); do
    arg="$("$jq" -r --argjson i "$i" '(.cmd // [])[$i]' "$record" 2>/dev/null)" || return 1
    # cmd is portable (no --root): restore native path spelling for bash.
    dfx::done::native_path_into arg "$arg"
    printf '%s\n' "$arg"
    prev="$arg"
  done
  if [ "$prev" != "--overwrite" ]; then
    printf '%s\n' "--overwrite"
  fi
}

# Read one field from a checkpoint record JSON (not the raw manifest).
# Echoes the raw JSON value or "".
dfx::done::record_field() {
  local record="$1" field="$2"
  [ -f "$record" ] || { printf ''; return 0; }
  dfx::done::load_json || { printf ''; return 0; }
  dsh::json::get "$record" ".${field} // empty" --default '' 2>/dev/null || printf ''
}

# Read the cumulative attempts count from one done record in a single jq fork.
# Legacy records without `attempts` count as 1.
dfx::done::attempts_from() {  # <record>
  local jq out
  jq="$(dfx::done::jq_bin)"
  out="$("$jq" -r '((.attempts // 1) | tonumber? // 1)' "$1" 2>/dev/null)"
  [ -n "$out" ] || out=1
  printf '%s' "$out"
}

# 0 if a processed marker exists for the unit and must not be re-fetched:
#   - done./skip.: always terminal
#   - empty.: terminal when written before today (UTC, D22), or when the
#     cumulative shared fail/empty attempt budget is exhausted
#   - fail.: retriable while the cumulative shared budget is not exhausted
#
# Units of a hist/loop type share one date_key directory, so every operation
# must be scoped to the unit's filename — a bare directory scan would treat
# a sibling unit's checkpoint as this unit's. When $2 (filename) is omitted
# the legacy directory-wide scan applies (used by tests).
dfx::done::is_processed() {
  local base="$1" filename="${2:-}" manifest="${3:-}" p
  local patterns=()
  local today finished attempts
  today="$(date -u +%Y-%m-%d)"
  if [ -n "$filename" ]; then
    patterns=("$base/done.$filename.json" "$base/empty.$filename.json" \
              "$base/skip.$filename.json" "$base/fail.$filename.json")
  else
    patterns=("$base"/done.*.json "$base"/empty.*.json \
              "$base"/skip.*.json "$base"/fail.*.json)
  fi
  for p in "${patterns[@]}"; do
    [ -e "$p" ] || continue
    case "${p##*/}" in
      done.*)
        # A hash snapshot that disagrees with the manifest means the data
        # file was replaced after this checkpoint was written.
        if dfx::done::hash_mismatch "$p" "$manifest"; then continue; fi
        return 0
        ;;
      skip.*) return 0 ;;
      empty.*|fail.*)
        if dfx::done::hash_mismatch "$p" "$manifest"; then continue; fi
        attempts="$(dfx::done::attempts_from "$p")"
        [ "${attempts:-1}" -ge "$DFX_DONE_MAX_ATTEMPTS" ] && return 0
        # D22: an empty. from an earlier UTC day is terminal regardless of
        # the attempt count.
        case "${p##*/}" in
          empty.*)
            finished="$(dfx::done::record_field "$p" finished_at_utc)"
            [ -n "$finished" ] || finished="$(dfx::done::record_field "$p" finished_at)"
            case "$finished" in "$today"*) ;; *) return 0 ;; esac
            ;;
        esac
        ;;
    esac
  done
  return 1
}

# Number of fail.* records for one unit (wrapper retry counter input).
dfx::done::fail_count() {
  local base="$1" filename="${2:-}"
  if [ -n "$filename" ]; then
    ls "${base}" 2>/dev/null | grep -c "^fail\.$filename\.json$"
  else
    ls "${base}" 2>/dev/null | grep -c '^fail\.'
  fi
}

# Remove every checkpoint variant of one unit. With $2 (filename) only that
# unit's records are removed; without it, every record in the directory.
# Commit one fetch unit's checkpoint: a PURE function of (exit code, manifest).
#
# Extracted from fetch_wrapper.sh so the batch tier can commit units it fetched
# in --fetch-batch mode without forking the checkpoint rules (the wrapper and
# the batch must agree byte for byte on what a record looks like). Prints the
# unit's WRAPPER_RESULT line and returns its exit code.
#
# <root> <source> <type> <unit_tag> <done_base> <filename> <manifest_rel>
#   <manifest_abs> <data_rel> <exit_code> <started_at> <finished_at>
#   <cmd_json> <dry_run>
dfx::done::commit_unit() {
  local root="$1" source="$2" ftype="$3" unit_tag="$4" base="$5" filename="$6"
  local manifest_rel="$7" manifest_abs="$8" data_rel="$9" exit_code="${10}"
  local started_at="${11}" finished_at="${12}" cmd_json="${13}" dry_run="${14:-0}"
  local prefix="" rebuilt=0 count_attempt=1 rows="" status="" record_path=""

  case "$exit_code" in
    0)
      rows="$(dfx::done::manifest_field "$manifest_abs" rows)"
      prefix="$(dfx::done::prefix_for_exit 0 "$rows")"
      ;;
    6)
      # Parquet existed from an earlier run: idempotent backfill. Only mark
      # done. when the manifest proves a successful write.
      status="$(dfx::done::manifest_field "$manifest_abs" status)"
      if [ "$status" = "success" ] || [ "$status" = "empty" ]; then
        rows="$(dfx::done::manifest_field "$manifest_abs" rows)"
        prefix="$(dfx::done::prefix_for_exit 0 "$rows")"
        dfx::log::debug "BACKFILL ${unit_tag}: manifest verified, writing ${prefix}"
        # The original batch invocation is unknowable from raw/manifest; mark
        # this as a rebuild instead of attributing a stale cmd to the unit.
        rebuilt=1
        cmd_json="[]"
        exit_code=0
        # A backfilled done. unit is terminal at the next gate, so the budget
        # need not move. A backfilled empty. unit stays retriable, and the
        # empty data file keeps python returning exit 6 on every retry -- the
        # backfill MUST consume an attempt here, or the same empty. record is
        # rewritten forever (same stamps, same attempts) and never terminates.
        if [ "$prefix" = "empty." ]; then
          count_attempt=1
        else
          count_attempt=0
        fi
      else
        dfx::log::warn "${unit_tag}: exit 6 without a success manifest"
      fi
      ;;
    5) prefix="skip." ;;
    130) prefix="" ;;              # interrupted: no record
    *) prefix="fail." ;;
  esac

  if [ -n "$prefix" ] && [ "$dry_run" -eq 0 ]; then
    record_path="$(dfx::done::write "$base" "$filename" "$prefix" "fetch" \
      "$source" "$ftype" "$manifest_rel" "$manifest_abs" "$exit_code" \
      "$started_at" "$finished_at" "$cmd_json" "$data_rel" "$rebuilt" \
      "$count_attempt")"
    # A failed unit is reported here (WARNING) and only here: the batch tier
    # aggregates the WRAPPER_RESULT rows into counts without re-echoing them.
    if [ "$prefix" = "fail." ]; then
      dfx::log::warn "FAIL ${unit_tag} (exit=${exit_code})"
    else
      dfx::log "DONE ${unit_tag}: ${prefix}"
    fi

    # D25: fire-and-forget only on done. (normal 0 or exit-6 backfill).
    # empty./fail./skip. and 130 never reach here; a disabled queue is a no-op.
    if [ "$prefix" = "done." ] && [ -n "$record_path" ]; then
      if [ "$rebuilt" -eq 1 ]; then
        dfx::event::emit_done "$unit_tag" "backfill" "$record_path" \
          "$manifest_abs" "$finished_at"
      else
        dfx::event::emit_done "$unit_tag" "fetch" "$record_path" \
          "$manifest_abs" "$finished_at"
      fi
    fi
  fi

  echo -e "WRAPPER_RESULT\t${exit_code}\t${prefix:-none}\t${unit_tag}"
  return "$exit_code"
}

# Fast, hash-free variant of is_processed for the batch pre-filter.
#
# Terminal rules match is_processed (done./skip. always; empty./fail. terminal
# once the cumulative shared attempt budget is exhausted; older empty.
# terminal), EXCEPT the manifest hash snapshot check: that would mean reading
# every manifest for every item, which is exactly the per-unit cost the
# pre-filter exists to avoid. The trade-off only matters when a parquet is
# rewritten out of band while its record survives -- the wrapper still runs
# the full is_processed for every unit it executes, and
# `fetch_batch.sh --no-prefilter` gives the strict path when in doubt.
dfx::done::is_processed_fast() {  # <base> <filename> -> 0 when terminal
  local base="$1" filename="$2" record today finished attempts
  [ -e "$base/skip.$filename.json" ] && return 0
  [ -e "$base/done.$filename.json" ] && return 0
  today="$(date -u +%Y-%m-%d)"
  record="$base/empty.$filename.json"
  if [ -e "$record" ]; then
    attempts="$(dfx::done::attempts_from "$record")"
    [ "${attempts:-1}" -ge "$DFX_DONE_MAX_ATTEMPTS" ] && return 0
    finished="$(dfx::done::record_field "$record" finished_at_utc)"
    [ -n "$finished" ] || finished="$(dfx::done::record_field "$record" finished_at)"
    case "$finished" in "$today"*) ;; *) return 0 ;; esac
  fi
  record="$base/fail.$filename.json"
  if [ -e "$record" ]; then
    attempts="$(dfx::done::attempts_from "$record")"
    [ "${attempts:-1}" -ge "$DFX_DONE_MAX_ATTEMPTS" ] && return 0
  fi
  return 1
}

# Remove one checkpoint file, normalizing backslashes before calling rm.
# Deletion failures must propagate: a stale empty./fail. record would leak its
# cumulative attempts into the replacement record (or coexist with a new done.).
dfx::done::unlink() {  # <path>
  local p="${1//\\//}"
  [ -e "$p" ] || [ -L "$p" ] || return 0
  rm -f "$p" || return 1
}

dfx::done::clear() {
  local base="$1" filename="${2:-}" p
  if [ -n "$filename" ]; then
    # Enumerate prefixes explicitly: `*"$filename.json"` would match sibling
    # units whose names share a suffix (e.g. ticker `C` deleting `done.AAC.json`).
    for p in "$base/done.$filename.json" "$base/empty.$filename.json" \
             "$base/fail.$filename.json" "$base/skip.$filename.json"; do
      dfx::done::unlink "$p" || return 1
    done
    return 0
  fi
  [ -d "$base" ] || return 0
  for p in "$base"/done.*.json "$base"/empty.*.json "$base"/fail.*.json "$base"/skip.*.json; do
    dfx::done::unlink "$p" || return 1
  done
  return 0
}

# Map (exit code, rows) -> checkpoint prefix. Echoes the prefix or an empty
# string when no record must be written (exit 130).
dfx::done::prefix_for_exit() {
  local code="$1" rows="${2:-}"
  case "$code" in
    0) [ "${rows:-0}" -gt 0 ] && printf 'done.' || printf 'empty.' ;;
    5) printf 'skip.' ;;
    130) printf '' ;;
    *) printf 'fail.' ;;
  esac
}

# Read one field from a manifest JSON. Echoes the raw JSON value or "".
dfx::done::manifest_field() {
  # One jq fork instead of the dsh wrapper (measured 140 ms vs 40 ms), which
  # matters because every unit reads `rows` and sometimes `status`.
  local manifest="$1" field="$2"
  [ -f "$manifest" ] || { printf ''; return 0; }
  local jq; jq="$(dfx::done::jq_bin)"
  local value
  value="$("$jq" -r --arg f "$field" '.[$f] // empty' "$manifest" 2>/dev/null)"
  if [ -n "$value" ]; then
    printf '%s' "$value"
    return 0
  fi
  # Fallback: a JSON object with an empty-string field, or jq unavailable.
  dfx::done::load_json || { printf ''; return 0; }
  dsh::json::get "$manifest" ".${field} // empty" --default '' 2>/dev/null || printf ''
}

# Return 0 when a done record's data_hash snapshot disagrees with the
# manifest's authoritative hash. Legacy records without a hash, or a missing
# manifest, are treated as unknown and never invalidate a checkpoint.
dfx::done::hash_mismatch() {
  local record="$1" manifest="${2:-}"
  [ -n "$manifest" ] && [ -f "$manifest" ] || return 1
  dfx::py - "$record" "$manifest" <<'PYEOF'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        record_hash = json.load(fh).get("data_hash", "")
    with open(sys.argv[2], encoding="utf-8") as fh:
        manifest_hash = json.load(fh).get("data_hash", "")
except (OSError, ValueError, AttributeError):
    sys.exit(1)
record_hash = str(record_hash or "")
manifest_hash = str(manifest_hash or "")
sys.exit(0 if record_hash and manifest_hash and record_hash != manifest_hash else 1)
PYEOF
}

# Shared timestamp-field bundle for done records (D26).
#
# The manifest written by the Python tier already carries the full stamp
# contract: timezone (IANA zone), started_at/finished_at (local, offset-aware),
# started_at_utc/finished_at_utc (canonical Z, the sort key) and
# duration_seconds. Done records mirror those fields so every artifact is
# self-describing and downstream ordering uses the UTC copies.
#
# Reading the manifest is free here: the caller already forks jq for status /
# rows / hash. On a failure path with no (or a legacy) manifest, fall back to
# the wrapper's UTC timestamps with timezone="UTC" -- old data stays readable.
#
# stdout: one compact JSON object with the six stamp fields.
dfx::done::stamp_json() {  # <manifest_abs> <fallback_started> <fallback_finished>
  local manifest="${1:-}" fs="${2:-}" ff="${3:-}"
  local jq; jq="$(dfx::done::jq_bin)"
  local blank='{"timezone":"UTC","started_at":"","finished_at":"","started_at_utc":"","finished_at_utc":"","duration_seconds":0}'
  if [ -z "$manifest" ] || [ ! -f "$manifest" ]; then
    printf '%s' "$blank" | "$jq" -c --arg s "$fs" --arg f "$ff" \
      '.started_at=$s | .finished_at=$f | .started_at_utc=$s | .finished_at_utc=$f'
    return
  fi
  "$jq" -c \
    --arg s "$fs" --arg f "$ff" \
    '{timezone:(.timezone // "UTC"),
      started_at:(.started_at // $s), finished_at:(.finished_at // $f),
      started_at_utc:(.started_at_utc // $s), finished_at_utc:(.finished_at_utc // $f),
      duration_seconds:(.duration_seconds // 0)}' \
    "$manifest" 2>/dev/null || printf '%s' "$blank"
}

# Lexically collapse ".." segments in a relative path (no filesystem access).
# e.g. scripts/utils/../clean_wrapper.sh -> scripts/clean_wrapper.sh.
dfx::done::normalize_rel() {  # <relative-path>
  local p="${1//\\//}" out=() seg
  IFS='/' read -r -a seg <<< "$p"
  for seg in "${seg[@]}"; do
    case "$seg" in
      ""|.) continue ;;
      ..)
        if [ "${#out[@]}" -gt 0 ]; then unset 'out[${#out[@]}-1]'; fi
        ;;
      *) out+=("$seg") ;;
    esac
  done
  local result
  result="$(IFS=/; echo "${out[*]}")"
  printf '%s\n' "${result:-.}"
}

# Render the wrapper invocation as a JSON argv array for the done record.
# The stored command is portable: the script and path-flag values are made
# project-relative and ".." segments are collapsed. --root is deliberately
# DROPPED (with its value) -- it is environment-specific and must not be baked
# into a portable cmd; the --run replay path re-injects the caller's root.
# jq rather than python: a python start is ~0.24 s per unit and this runs on
# every one of them.
dfx::done::command_json() {  # <script> [args...]
  local script="$1"; shift
  local jq; jq="$(dfx::done::jq_bin)"
  local project="${DFX_PROJECT_DIR:-}"

  local -a argv=() path_arg_idx=()
  local arg skip_root_value=0 rel="" prev_was_path=0 idx
  for arg in "$@"; do
    # Drop --root and the token that follows it (the environment-specific root).
    if [ "$skip_root_value" -eq 1 ]; then
      skip_root_value=0
      continue
    fi
    if [ "$arg" = "--root" ]; then
      skip_root_value=1
      continue
    fi
    # Path-flag values are made project-relative.
    if [ "$prev_was_path" -eq 1 ]; then
      _dfx_done_rel_into rel "$arg" "$project"
      arg="$rel"
      path_arg_idx+=("${#argv[@]}")
    fi
    prev_was_path=0
    case "$arg" in
      --fetch-done|--run|--manifest|--outfile) prev_was_path=1 ;;
    esac
    argv+=("$arg")
  done
  _dfx_done_rel_into rel "$script" "$project"
  script="$rel"
  # Collapse interior ".." segments (e.g. scripts/utils/../clean_wrapper.sh)
  # without touching the filesystem: a pure lexical normalize.
  script="$(dfx::done::normalize_rel "$script")"
  # Normalize only values we relativized (tracked by index) -- never touch
  # ordinary flags/values that merely contain ".." as text.
  for i in "${!path_arg_idx[@]}"; do
    idx="${path_arg_idx[$i]}"
    case "${argv[$idx]}" in
      /*|[A-Za-z]:[\\/]*) : ;;  # absolute (outside project): keep verbatim
      *) argv[$idx]="$(dfx::done::normalize_rel "${argv[$idx]}")" ;;
    esac
  done
  # NUL-joined payload with an explicit sentinel. Filtering empty segments and
  # dropping the sentinel is robust across jq versions: older jq may omit the
  # trailing empty from split(), in which case a bare [:-1] would silently drop
  # the last real argument (seen on the container's jq 1.6/1.7).
  { printf '%s\0' "$script" "${argv[@]}"; printf '%s\0' '__DFX_CMD_END__'; } \
    | "$jq" -Rs 'split("\u0000") | map(select(length > 0)) | .[:-1]' 2>/dev/null || printf '[]'
}

# Write one checkpoint record for the unit.
#
# usage: dfx::done::write <base> <filename> <prefix> <stage> <source> <type> \
#            <manifest_rel> <manifest_abs> <exit_code> <started_at> <finished_at> \
#            [cmd_json] [data_rel] [rebuilt] [count_attempt]
#
# rows/status/error/data_hash are projected from <manifest_abs>; the record
# stores root-relative <manifest_rel> and <data_rel>, a data_hash snapshot,
# and the wrapper's own argv as <cmd_json>. Replaces any sibling variant
# first (mutual exclusion). A failure with no manifest yet still records with
# rows=0 / status="unknown".
# count_attempt defaults to 1 (a real fetch attempt); idempotent backfills pass
# 0 so a rebuilt record does not consume the retry budget.
dfx::done::write() {
  # Record = pure function of (exit code, manifest) + wrapper context.
  # jq instead of python: one fork (~25 ms) instead of an interpreter start
  # (~240 ms) on every unit. The JSON shape, key order and 2-space indent match
  # what the python writer produced, so existing readers are unaffected.
  #
  # <base> <filename> <prefix> <stage> <source> <type> <manifest_rel>
  #   <manifest_abs> <exit_code> <started_at> <finished_at>
  #   [cmd_json] [data_rel] [rebuilt] [count_attempt]
  local base="$1" filename="$2" prefix="$3" stage="$4" source="$5" ftype="$6"
  local manifest_rel="$7" manifest_abs="$8" exit_code="$9" started_at="${10}" finished_at="${11}"
  local cmd_json="${12:-[]}" data_rel="${13:-}" rebuilt="${14:-0}" count_attempt="${15:-1}"

  [ -n "$prefix" ] || return 0
  local jq; jq="$(dfx::done::jq_bin)"

  # Manifest facts in one fork; a missing/garbage manifest keeps the defaults.
  # Stamp fields ride along in the same fork (D26): no extra jq/python startup.
  local facts='{"status":"unknown","rows":0,"error":"","data_hash":"","timezone":"UTC","started_at":"","finished_at":"","started_at_utc":"","finished_at_utc":"","duration_seconds":0}'
  if [ -f "$manifest_abs" ]; then
    local parsed
    parsed="$("$jq" -c --arg s "$started_at" --arg f "$finished_at" \
      '{status:(.status // "unknown"), rows:(.rows // 0),
        error:(.error // ""), data_hash:(.data_hash // ""),
        timezone:(.timezone // "UTC"),
        started_at:(.started_at // $s), finished_at:(.finished_at // $f),
        started_at_utc:(.started_at_utc // $s), finished_at_utc:(.finished_at_utc // $f),
        duration_seconds:(.duration_seconds // 0)}' \
      "$manifest_abs" 2>/dev/null)" && [ -n "$parsed" ] && facts="$parsed"
  fi
  # A manifest may predate the stamp contract (only status/rows/hash) or be
  # absent altogether: fill any blank stamp field from the wrapper's UTC clock.
  # `//` treats "" as truthy in jq, so test explicitly for empty strings --
  # otherwise an early failure with no manifest would have no UTC stamp (D22).
  facts="$(printf '%s' "$facts" | "$jq" -c \
    --arg s "$started_at" --arg f "$finished_at" \
    '.timezone=(if .timezone == "" then "UTC" else .timezone end) |
     .started_at=(if .started_at == "" then $s else .started_at end) |
     .finished_at=(if .finished_at == "" then $f else .finished_at end) |
     .started_at_utc=(if .started_at_utc == "" then $s else .started_at_utc end) |
     .finished_at_utc=(if .finished_at_utc == "" then $f else .finished_at_utc end) |
     .duration_seconds=(.duration_seconds // 0)')"

  local target="$base/${prefix}${filename}.json"
  mkdir -p "$base" || return 1

  # Attempt budget: inherit the cumulative attempts for THIS unit BEFORE the
  # mutual exclusion clear, then add count_attempt. --run replay injects
  # --overwrite (which clears every variant), so the original count travels
  # in DFX_REPLAY_ATTEMPTS instead. Explicit --overwrite omits both and resets
  # the budget to count_attempt.
  local prev=0 attempts prev_attempts stale=""
  case "${DFX_REPLAY_ATTEMPTS:-}" in
    ''|*[!0-9]*)
      for stale in "$base/empty.$filename.json" "$base/fail.$filename.json"; do
        [ -e "$stale" ] || continue
        prev_attempts="$(dfx::done::attempts_from "$stale")"
        [ "${prev_attempts:-1}" -gt "$prev" ] && prev="$prev_attempts"
      done
      ;;
    *) prev="$DFX_REPLAY_ATTEMPTS" ;;
  esac
  attempts=$((prev + count_attempt))

  # Mutual exclusion: clear every variant of THIS unit before writing.
  # Enumerate the four prefixes explicitly rather than `*"$filename".json`,
  # which would delete sibling units sharing a suffix (e.g. `C` vs `AAC`).
  for stale in "$base/done.$filename.json" "$base/empty.$filename.json" \
               "$base/fail.$filename.json" "$base/skip.$filename.json"; do
    dfx::done::unlink "$stale" || return 1
  done

  local tmp="$target.tmp.$$"
  if ! printf '%s' "$facts" | "$jq" \
      --arg stage "$stage" --arg unit "$filename" --arg source "$source" \
      --arg ftype "$ftype" --arg code "$exit_code" --arg started "$started_at" \
      --arg finished "$finished_at" --arg manifest "$manifest_rel" \
      --arg data "$data_rel" --arg raw_cmd "$cmd_json" --arg rebuilt "$rebuilt" \
      --argjson attempts "$attempts" \
      '{
         stage: $stage,
         unit: $unit,
         source: $source,
         type: $ftype,
         exit_code: ($code | tonumber? // 0),
         status: .status,
         rows: .rows,
         error: .error,
         timezone: .timezone,
         started_at: .started_at,
         finished_at: .finished_at,
         started_at_utc: .started_at_utc,
         finished_at_utc: .finished_at_utc,
         duration_seconds: .duration_seconds,
         attempts: $attempts,
         manifest_path: $manifest,
         data_path: $data,
         data_hash: .data_hash,
         cmd: (if $rebuilt == "1" then [] else ($raw_cmd | fromjson? // []) end),
         rebuilt: ($rebuilt == "1")
       }' > "$tmp" 2>/dev/null; then
    dfx::done::unlink "$tmp" || true
    return 1
  fi
  mv -f "$tmp" "$target" || { dfx::done::unlink "$tmp" || true; return 1; }
  printf '%s\n' "$target"
}

