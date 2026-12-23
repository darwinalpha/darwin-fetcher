#!/usr/bin/env bash
set -u
CT=""; DATE=""; ROOT="."
while [ $# -gt 0 ]; do
  case "$1" in
    --clean-type) CT="$2" ;;
    --date) DATE="$2" ;;
    --root) ROOT="$2" ;;
  esac
  shift
done
ROOT="${ROOT:-.}"
mkdir -p "$ROOT/data/select/${DATE}/${CT}"
printf '{"schema_version":"1","stage":"select","clean_type":"%s","date":"%s","rows":%s}\n' \
  "$CT" "$DATE" "${STUB_SELECT_ROWS:-5}" > "$ROOT/data/select/${DATE}/${CT}/_manifest.json"
echo "select ${DATE} ${CT}" >> "$ROOT/.stub_select_calls"
case "${STUB_SELECT_EXIT:-0}" in
  0)  printf 'SELECT_RESULT\t0\t%s\t[{"rows":%s,"unit":"%s@%s"}]\n' \
        "$CT" "${STUB_SELECT_ROWS:-5}" "$CT" "$DATE" ;;
  5)  echo "skip: no data covers this date" >&2; exit 5 ;;
  7)  echo "cache unavailable" >&2; exit 7 ;;
  130) exit 130 ;;
  *)  echo "engine failure" >&2; exit 1 ;;
esac
exit 0
