#!/usr/bin/env bash
while [ $# -gt 0 ]; do
  if [ "$1" = "-d" ]; then shift; printf "%s\n" "$1" > "C:/coding/darwin-fetcher/.pytest-basetemp/test_transport_posts_payload_v0/payload.json"; fi
  shift
done
printf '{"errcode":0}\n200\n'
