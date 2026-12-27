#scripts/lib/stats.sh
# stats.sh - stage-summary bridge to darwin-shell's dsh::stats.
#
# The batch tiers already compute their own counters while walking checkpoint
# records; this module does NOT replace that business logic. It only takes the
# final counts, records them in dsh::stats (so --notify can render a message via
# dsh::notify::from_result), and prints the SUMMARY line in the exact legacy
# format the integration tests assert on.
#
# Libraries never exit; callers own control flow.

# Prevent double-sourcing.
if [ -n "${_DFX_STATS_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_STATS_LOADED=1

# Load darwin-shell's stats module (and notify when requested later).
dfx::stats::load_dsh() {
  dfx::dsh::use stats >/dev/null 2>&1 || return 1
  declare -F dsh::stats::init >/dev/null 2>&1
}

# Record one stage's final counts and emit the legacy SUMMARY line.
#
# Usage: dfx::stats::summary <label> <total> <done> <empty> <skip> <fail> <other>
#                            [config_skip]
#   <label> is the suffix after "SUMMARY" (e.g. "" or "(select)"). When empty
#   the line is `SUMMARY total=...`; otherwise `SUMMARY (select) total=...`.
#   Counts are recorded into dsh::stats under fixed dimension names so notify
#   can consume them without knowing each stage's variable names.
#
# Writes the SUMMARY to stderr (never stdout: stdout is the machine contract).
# Record counts into dsh::stats without printing a SUMMARY line. Used by
# stages whose legacy format differs (derive uses `ok=` instead of `done=`).
# Usage: dfx::stats::record_only <total> <done> <empty> <skip> <fail> <other>
dfx::stats::record_only() {
  dfx::stats::load_dsh >/dev/null 2>&1 || return 0
  dsh::stats::init --dims 'total,done,empty,skip,fail,other' >/dev/null 2>&1 || return 0
  dsh::stats::record total "$1" >/dev/null 2>&1 || true
  dsh::stats::record done "$2" >/dev/null 2>&1 || true
  dsh::stats::record empty "$3" >/dev/null 2>&1 || true
  dsh::stats::record skip "$4" >/dev/null 2>&1 || true
  dsh::stats::record fail "$5" >/dev/null 2>&1 || true
  dsh::stats::record other "$6" >/dev/null 2>&1 || true
  # Materialise the flat result array once so --notify can call
  # dsh::notify::from_result without knowing the stage's counters.
  declare -gA RESULT=()
  dsh::stats::result --into RESULT >/dev/null 2>&1 || true
  return 0
}

# Interrupt handler shared by the batch tiers: report what ran so far, then
# exit 130. Without it an interrupted cron run is silent (old-fetch registered
# a stats cleanup for exactly this reason). The EXIT trap still runs, so temp
# files are cleaned either way.
# Usage: trap 'dfx::stats::on_signal INT' INT
dfx::stats::on_signal() {  # <signal-name>
  local sig="${1:-INT}"
  dfx::log::warn "INTERRUPTED by SIG${sig}: notifying partial result"
  if [ "${NOTIFY:-0}" = "1" ]; then
    # An early signal may arrive before any stage recorded its counters.
    if ! declare -p RESULT >/dev/null 2>&1; then
      dfx::stats::record_only 0 0 0 0 0 0
    fi
    dfx::notify::send_result interrupt 130 "${STARTED_AT:-}" || true
  fi
  exit 130
}

dfx::stats::summary() {
  local label="$1" total="$2" done_n="$3" empty_n="$4" skip_n="$5" fail_n="$6" other_n="$7"
  local config_skip="${8:-}"
  local line="SUMMARY"
  [ -n "$label" ] && line="$line $label"
  line="$line total=$total done=$done_n empty=$empty_n skip=$skip_n fail=$fail_n other=$other_n"
  [ -n "$config_skip" ] && line="$line config_skip=$config_skip"
  dfx::log "$line"
  dfx::stats::record_only "$total" "$done_n" "$empty_n" "$skip_n" "$fail_n" "$other_n"
}
