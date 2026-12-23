#scripts/lib/select_done.sh
# select_done.sh - the select-stage checkpoint contract.
#
# One select unit = one (clean_type, trade_date) pair. The done tree mirrors
# the batch's unit coordinates:
#   data/done/select/{date}/{prefix}{ct}.json
# with date = compact YYYYMMDD. Exactly one prefix per unit, mutually
# exclusive:
#   done.  success with rows > 0      (exit 0)
#   empty. success with rows == 0     (exit 0)
#   skip.  permanently skipped        (exit 5: no data covers this date)
#   fail.  retryable failure          (exit 1/2/3/4/7 and unknown)
# Exit 130 (interrupted) writes nothing. Exit 6 is resolved by the caller
# (idempotent done. backfill after verifying the output exists).
#
# Freshness is two-tiered (mirrors clean, D24):
#   scan tier (select_batch.sh): stat-only find -printf '%T@' over
#     data/clean/{ct}/{source}/{date_key}/*.parquet (via clean_parquet_scan.py)
#     joined against data/done/select (via select_done_scan.py). A unit is
#     STALE when its done record is missing or older than the newest clean
#     parquet mtime covering that date.
#   wrapper tier (select_wrapper.sh): authoritative gate -- done./empty. are
#     terminal only while input_latest_mtime == the current max clean mtime.
#     Disagreement means the unit must re-select. skip. is always terminal.
#     fail. is never terminal (always retried).
#
# Field boundary (mirrors clean, D23):
#   select sidecar manifests (python-owned) = output facts per clean_type:
#     rows, columns, data_hash, sources, conflicts, params, timestamps.
#   select done record (wrapper-owned) = unit snapshot: clean_type, date,
#     input_latest_mtime, outputs[], cmd argv, projected facts.

# Guard against double-sourcing.
if [ -n "${_DFX_SELECT_DONE_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_SELECT_DONE_LOADED=1

# shellcheck source=stage_done.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/stage_done.sh"

DFX_SELECT_DONE_DIR="${DARWIN_FETCHER_SELECT_DONE_DIR:-${DFX_SELECT_DONE_DIR:-${DFX_DONE_ROOT:-data/done}/select}}"
export DFX_SELECT_DONE_DIR

dfx::select::is_fresh() { dfx::stage_done::is_fresh "$@"; }
dfx::select::clear()    { dfx::stage_done::clear "$@"; }
dfx::select::write()    { dfx::stage_done::write select "$@"; }
