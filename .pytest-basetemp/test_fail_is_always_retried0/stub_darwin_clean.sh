#!/usr/bin/env bash
# Stub darwin-clean: driven by STUB_CLEAN_EXIT / STUB_CLEAN_ROWS.
# Emits a contract-shaped CLEAN_RESULT line on success.
set -u
ROOT="."
while [ $# -gt 0 ]; do
  case "$1" in --root) ROOT="$2" ;; esac
  shift
done
mkdir -p "$ROOT"
echo "clean-call" >> "$ROOT/.stub_clean_calls"
exit_code="${STUB_CLEAN_EXIT:-0}"
rows="${STUB_CLEAN_ROWS:-2}"
if [ "$exit_code" = "130" ]; then exit 130; fi
if [ "$exit_code" = "5" ]; then echo "stub skip" >&2; exit 5; fi
if [ "$exit_code" != "0" ]; then echo "stub clean failure" >&2; exit "$exit_code"; fi
out="data/clean/stk_ohlcv/baostock/20261127/20261127.parquet"
mkdir -p "$ROOT/$(dirname "$out")"
printf 'stub' > "$ROOT/$out"
printf 'CLEAN_RESULT\t0\t%s\t[{"clean_type": "stk_ohlcv", "path": "%s", "rows": %s, "data_hash": "sha256:stub", "empty": false, "data_size_bytes": 4}]\n' \
  "${STUB_UNIT:-stub-unit}" "$out" "$rows"
exit 0
