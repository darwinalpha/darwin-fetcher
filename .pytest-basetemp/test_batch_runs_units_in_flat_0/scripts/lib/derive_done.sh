#scripts/lib/derive_done.sh
# derive_done.sh - the derive-stage checkpoint contract.
#
# One derive unit = one (derived_clean_type, trade_date) pair. The done tree
# mirrors the batch's unit coordinates:
#   data/done/derive/{date}/{prefix}{ct}.json
# with date = compact YYYYMMDD. Prefixes are the same four as select (done./
# empty./skip./fail.), with one semantic shift:
#
#   Freshness is DEPS-based, not input-based. A derive unit's inputs are its
#   contract's depends_on select outputs (at lag 0 = same date, lag 1 = the
#   previous trade date). The unit must re-run when any dep's select output
#   changed. The batch scan (derive_done_scan.py) defines:
#     input_latest_mtime = max dep parquet mtime covering this unit
#   and the diff test stays the stage-1 shape "dep_mtime > recorded -> run",
#   so a stale unit is one whose deps moved after the last derive ran.
#   skip. is always terminal; fail. is never terminal.
#
# Field boundary (mirrors select_done.sh):
#   derive sidecar manifest (python-owned) = output facts per clean_type:
#     rows, deps snapshot, fields_formula, consistency, timestamps.
#   derive done record (wrapper-owned) = unit snapshot: clean_type, date,
#     input_latest_mtime (= deps max mtime), outputs[], cmd argv.

# Guard against double-sourcing.
if [ -n "${_DFX_DERIVE_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_DERIVE_DONE_LOADED=1

# shellcheck source=stage_done.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/stage_done.sh"

DFX_DERIVE_DONE_DIR="${DARWIN_FETCHER_DERIVE_DONE_DIR:-${DFX_DERIVE_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/derive}}"
export DFX_DERIVE_DONE_DIR

dfx::derive::is_fresh() { dfx::stage_done::is_fresh "$@"; }
dfx::derive::clear()    { dfx::stage_done::clear "$@"; }
dfx::derive::write()    { dfx::stage_done::write derive "$@"; }
