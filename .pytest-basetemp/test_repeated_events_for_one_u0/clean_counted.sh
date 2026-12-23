#!/usr/bin/env bash
echo x >> "C:/coding/darwin-fetcher/.pytest-basetemp/test_repeated_events_for_one_u0/clean_calls.txt"
exec "C:/coding/darwin-fetcher/.venv/Scripts/python.exe" -m darwin_fetcher.share.clean "$@"
