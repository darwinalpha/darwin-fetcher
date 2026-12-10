#!/usr/bin/env bash
# migrate_oldfetch_inventory.sh
# Read-only inventory + JSON sampler for the OLD darwin-fetch data tree.
#
# Runs against the production data root (default /data). It NEVER writes under
# SRC. It writes only to OUT (default /tmp/tmpdir):
#   OUT/inventory.tsv          relative_dir | json_count | sampled_file | data_path | parquet_exists
#   OUT/diagnostics.txt        JSON filename-pattern counts + examples + find errors
#   OUT/samples/<relative-dir>/<one-json>
#   OUT/sampled_paths.txt      every sampled path (one per line)
#   OUT/oldfetch_inventory.tar.gz   pack the above for scp back
#
# Usage:
#   bash migrate_oldfetch_inventory.sh [--src /data] [--out /tmp/tmpdir] [--force]
#   bash migrate_oldfetch_inventory.sh --src /data --out /tmp/tmpdir --with-done
#
# Sampling rule (per directory, deterministic, single pass):
#   1. prefer files matching *meta*.json
#   2. else the lexicographically first *.json
#   3. one file per directory. --with-done limits to paths containing /done/.
#
# Scalability: builds a sorted dir->files index once with awk/sort (O(N log N)).
# Never rescans the full file list per directory. Safe for >1M JSON files.
# Portability: find -print0, no GNU -printf. Existing non-empty OUT needs --force.

set -euo pipefail

SRC="/data"
OUT="/tmp/tmpdir"
FORCE=0
WITH_DONE=0

usage() {
  sed -n '2,22p' "$0" >&2
  exit 2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --src)       SRC="${2:?--src needs a directory}"; shift 2 ;;
    --out)       OUT="${2:?--out needs a directory}"; shift 2 ;;
    --force)     FORCE=1; shift ;;
    --with-done) WITH_DONE=1; shift ;;
    -h|--help)   usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

[ -d "$SRC" ] || { echo "SRC not a directory: $SRC" >&2; exit 2; }

if [ -e "$OUT" ]; then
  if [ "$FORCE" -ne 1 ]; then
    echo "OUT already exists: $OUT (use --force to reuse it)" >&2
    exit 2
  fi
fi
mkdir -p "$OUT/samples"
: > "$OUT/inventory.tsv"
: > "$OUT/diagnostics.txt"
: > "$OUT/sampled_paths.txt"
: > "$OUT/find.stderr"

TMP_FILES="$OUT/.files.tmp"
: > "$TMP_FILES"

log() { printf '%s\n' "$*" >> "$OUT/diagnostics.txt"; }

log "# collect JSON files ..."
find "$SRC" -type f -name '*.json' -print0 >> "$TMP_FILES" 2>>"$OUT/find.stderr" || true
find "$SRC" -type l -name '*.json' -print0 2>/dev/null \
  | while IFS= read -r -d '' p; do [ -f "$p" ] && printf '%s\0' "$p"; done \
  >> "$TMP_FILES" || true
log "# json files collected: $(tr -cd '\0' < "$TMP_FILES" | wc -c)"

log ""
log "# find stderr (first 20 lines)"
head -20 "$OUT/find.stderr" >> "$OUT/diagnostics.txt" 2>/dev/null || true

log ""
log "# JSON basename patterns (top 30)"
while IFS= read -r -d '' f; do
  b="${f##*/}"
  case "$b" in
    *.*) printf '%s\n' ".${b##*.}" ;;
    *)   printf '%s\n' '<no-ext>' ;;
  esac
done < "$TMP_FILES" | LC_ALL=C sort | uniq -c | sort -nr | head -30 \
  >> "$OUT/diagnostics.txt" || true

log ""
log "# Example JSON paths (first 30, relative to SRC)"
while IFS= read -r -d '' f; do printf '%s\n' "${f#"$SRC"/}"; done < "$TMP_FILES" \
  | LC_ALL=C sort | head -30 >> "$OUT/diagnostics.txt" || true

# Build dir -> count / first-meta / first-any index in ONE pass.
# Sort by directory then filename (NUL-safe via sort -z) so the first row per
# directory is deterministic; awk emits one TSV row per directory.
INDEX="$OUT/.index.tsv"
while IFS= read -r -d '' f; do
  printf '%s\t%s\n' "${f%/*}" "$f"
done < "$TMP_FILES" \
  | LC_ALL=C sort -t $'\t' -k1,1 -k2,2 \
  | awk -F '\t' '
      $1 != prev {
        if (NR > 1) print prev "\t" cnt "\t" first_meta "\t" first_any
        prev=$1; cnt=0; first_meta=""; first_any=""
      }
      { cnt++; if (first_any=="") first_any=$2;
        if (first_meta=="" && $2 ~ /meta.*\.json$/) first_meta=$2 }
      END { if (NR>0) print prev "\t" cnt "\t" first_meta "\t" first_any }
    ' > "$INDEX" || true
log ""
log "# directories with JSON: $(wc -l < "$INDEX")"

# Sample one JSON per directory.
while IFS=$'\t' read -r dir count first_meta first_any; do
  [ -n "$dir" ] || continue
  rel="${dir#"$SRC"/}"
  if [ "$WITH_DONE" -eq 1 ]; then
    case "/$rel/" in */done/*) ;; *) continue ;; esac
  fi

  first="$first_meta"
  [ -n "$first" ] || first="$first_any"
  if [ -z "$first" ]; then
    printf '%s\t%s\t-\t-\t-\n' "$rel" "$count" >> "$OUT/inventory.tsv"
    continue
  fi

  # Old fetcher stores manifest + done in one JSON; data_path points at parquet.
  data_path=""
  if command -v jq >/dev/null 2>&1; then
    data_path="$(jq -r '.data_path // empty' "$first" 2>/dev/null || true)"
  else
    data_path="$(sed -n 's/.*"data_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$first" | head -1)"
  fi
  parquet_state="-"
  if [ -n "$data_path" ]; then
    case "$data_path" in
      /*) pq="$data_path" ;;
      *)  pq="$SRC/$data_path" ;;
    esac
    if [ -e "$pq" ]; then parquet_state="yes"; else parquet_state="no"; fi
  fi

  dest_dir="$OUT/samples/$rel"
  mkdir -p "$dest_dir"
  cp -p "$first" "$dest_dir/"
  printf '%s\t%s\t%s\t%s\t%s\n' \
    "$rel" "$count" "${first#"$SRC"/}" "${data_path:--}" "$parquet_state" \
    >> "$OUT/inventory.tsv"
  printf '%s\n' "${first#"$SRC"/}" >> "$OUT/sampled_paths.txt"
done < "$INDEX"

tar -czf "$OUT/oldfetch_inventory.tar.gz" \
  -C "$OUT" inventory.tsv diagnostics.txt sampled_paths.txt samples find.stderr

printf 'SRC=%s\n' "$SRC"
printf 'out=%s\n' "$OUT"
printf 'dirs=%s sampled=%s\n' \
  "$(wc -l < "$OUT/inventory.tsv")" "$(wc -l < "$OUT/sampled_paths.txt")"
printf 'archive=%s\n' "$OUT/oldfetch_inventory.tar.gz"
