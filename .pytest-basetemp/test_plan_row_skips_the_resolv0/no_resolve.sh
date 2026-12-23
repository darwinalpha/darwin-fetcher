#!/usr/bin/env bash
for a in "$@"; do [ "$a" = --resolve-paths ] && exit 2; done
echo '{"status": "success", "rows": 1}' > /dev/null
exit 0
