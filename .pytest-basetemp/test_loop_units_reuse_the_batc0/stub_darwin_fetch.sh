#!/usr/bin/env bash
# Stub darwin-fetch: resolves paths for daily cross-section types only and
# simulates fetch outcomes driven by STUB_EXIT / STUB_ROWS / STUB_STATUS.
# The resolve-paths TSV mirrors the real contract: data_rel, manifest_rel,
# date_key, filename, datex, resolved date.
set -u
MODE=""; DATE=""; ROOT="."; SYMBOL=""; ITEMS=0; START_D=""; END_D=""
while [ $# -gt 0 ]; do
  case "$1" in
    --resolve-paths) MODE="paths" ;;
    --date) DATE="$2" ;;
    --root) ROOT="$2" ;;
    --symbol) SYMBOL="$2" ;;
    --start-date) START_D="$2" ;;
    --end-date) END_D="$2" ;;
    --items-stdin) ITEMS=1 ;;
    --fetch-batch) MODE="batch" ;;
  esac
  shift
done
if [ "$MODE" = "batch" ]; then
  # --fetch-batch protocol: id<TAB>type<TAB>date<TAB>symbol in,
  # 10-field TSV out (one line per unit). Counts as ONE process for the
  # "one process per date" assertion.
  mkdir -p "$ROOT"
  mkdir -p "$ROOT"
  echo "batch ${ROOT}" >> "$ROOT/.stub_batches"
  while IFS='|' read -r __id __type __date __sym __start __end; do
    [ -n "$__id" ] || continue
    if [ -n "$__start" ]; then
      __d="${__start//-/}_${__end//-/}"
    else
      __d="${__date//-/}"
    fi
    __rel="data/raw/baostock/${__type}/${__d}/${__id}.parquet"
    mkdir -p "$ROOT/$(dirname "$__rel")"
    printf '{"schema_version": "1", "status": "success", "exit_code": 0, "rows": 5, "params": {}, "data_hash": "sha256:stub-%s", "error": ""}\n' \
      "$__id" > "$ROOT/$__rel.meta.json"
    printf '%s|0|%s|%s.meta.json|%s|%s|5|2026-12-04T10:00:00+00:00|2026-12-04T10:00:01+00:00|\n' \
      "$__id" "$__rel" "$__rel" "$__d" "$__id"
  done
  exit 0
fi

RESOLVED_DATE="$DATE"
if [ -z "$DATE" ]; then
  # The real python tier defaults --date to the last trading day of the
  # type's exchange.
  RESOLVED_DATE="2026-12-04"
fi
DATE_C="${RESOLVED_DATE//-/}"
# hist units carry a range: the path contract is start_date_c_end_date_c.
if [ -n "$START_D" ] && [ -n "$END_D" ]; then
  DATE_C="${START_D//-/}_${END_D//-/}"
fi
# hist units carry a range: the path contract is start_date_c_end_date_c.
if [ -n "$START_D" ] && [ -n "$END_D" ]; then
  DATE_C="${START_D//-/}_${END_D//-/}"
fi
# Loop units are named by their symbol (filename={symbol}); cross-section units
# by the date. The batch pre-filter reads this back, so the stub must mirror it.
FILENAME="${SYMBOL:-$DATE_C}"
DATA_REL="data/raw/baostock/stock_daily/${DATE_C}/${FILENAME}.parquet"
MANIFEST_REL="${DATA_REL}.meta.json"
if [ "$MODE" = "paths" ]; then
  # Optional audit trail of resolve calls (B1 tests assert the batch does not
  # pay one per unit).
  if [ "${STUB_LOG_PATHS:-0}" = "1" ]; then
    echo "paths ${SYMBOL:-}" >> "$ROOT/.stub_path_calls"
  fi
  # --items-stdin: one line per item, item first (the shell batch helper).
  if [ "$ITEMS" = "1" ]; then
    while IFS= read -r item; do
      [ -n "$item" ] || continue
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$item" \
        "data/raw/baostock/stock_daily/${DATE_C}/${item}.parquet" \
        "data/raw/baostock/stock_daily/${DATE_C}/${item}.parquet.meta.json" \
        "$DATE_C" "$item" "${STUB_DATEX:-2026-12-04}" "$RESOLVED_DATE"
    done
    exit 0
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$DATA_REL" "$MANIFEST_REL" "$DATE_C" "$FILENAME" \
    "${STUB_DATEX:-2026-12-04}" "$RESOLVED_DATE"
  exit 0
fi
# fetch mode: count invocations, then honor the protocol
mkdir -p "$ROOT"
echo "fetch ${DATE_C} ${SYMBOL}" >> "$ROOT/.stub_calls"
if [ "${STUB_LOG_ENV:-0}" = "1" ]; then
  echo "proxy=${HTTPS_PROXY:-}" >> "$ROOT/.stub_env"
fi
echo "${DFX_DATEX:-none}" >> "$ROOT/.stub_datex"
if [ "${STUB_EXIT:-0}" = "130" ]; then exit 130; fi
if [ "${STUB_EXIT:-0}" = "6" ]; then exit 6; fi  # parquet existed: manifest untouched
if [ "${STUB_EXIT:-0}" = "2" ]; then echo "stub config error" >&2; exit 2; fi
mkdir -p "$ROOT/$(dirname "$MANIFEST_REL")"
printf '{"schema_version": "1", "status": "%s", "exit_code": %s, "rows": %s, "params": {"source": "baostock", "type": "stock_daily", "date": "%s"}, "data_hash": "sha256:stub", "error": ""}\n' \
  "${STUB_STATUS:-success}" "${STUB_EXIT:-0}" "${STUB_ROWS:-5}" "$RESOLVED_DATE" \
  > "$ROOT/$MANIFEST_REL"
exit "${STUB_EXIT:-0}"
