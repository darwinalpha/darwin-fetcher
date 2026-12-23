#!/usr/bin/env bash
set -u
fetch_done=""; while [ $# -gt 0 ]; do
  case "$1" in --fetch-done) fetch_done="$2"; shift 2 ;; *) shift ;; esac
done
tag="$(basename "$fetch_done")"
printf "start %s %s\n" "$tag" "$(date +%s%N)" >> "$STUB_TIMELINE"
sleep 0.6
printf "end %s %s\n" "$tag" "$(date +%s%N)" >> "$STUB_TIMELINE"
printf "WRAPPER_RESULT\t0\tdone.\t%s\n" "$tag"
exit 0
