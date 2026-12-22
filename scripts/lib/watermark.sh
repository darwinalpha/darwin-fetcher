#scripts/lib/watermark.sh
# watermark.sh - aggregate index over the clean done tree.
#
# Watermarks live at data/done/clean/_watermark/{clean_type}/{source}.json.
# They are an aggregate index, so total_done counts clean UNITS per clean_type
# (not output files). Two entry points share one python core:
#
#   dfx::watermark::update <record_abs> <root> <now>   # one clean event
#   dfx::watermark::rebuild <root> <now>              # rescan the whole tree
#
# Rebuild deletes stale watermark files (a (clean_type, source) pair with no
# surviving checkpoint is dropped) and replays every done./empty./skip. record
# in finished_at order, so the last completed unit supplies the latest_* facts.
# fail. records are checkpoints of failed units and never count.

if [ -n "${_DFX_WATERMARK_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_DFX_WATERMARK_LOADED=1

dfx::watermark::python() {  # <mode> <root> <now> [record_path]
  dfx::py - "$1" "$2" "$3" "${4:-}" <<'PYEOF'
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(newline="\n")


def sort_key(rec):
    """Absolute instant for ordering, robust to mixed timezone formats.

    Prefers finished_at_utc (canonical Z). Legacy records without that field
    fall back to parsing finished_at as an ISO-8601 string with an offset (or
    a bare Z), so old UTC data and new exchange-local data sort together.
    """
    text = str(rec.get("finished_at_utc") or "")
    if not text:
        text = str(rec.get("finished_at") or "")
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return text


mode, root, now, record_arg = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]
done_root = Path(os.environ.get("DFX_CLEAN_DONE_DIR", "data/done/clean"))
if not done_root.is_absolute():
    done_root = root / done_root
wm_root = done_root / "_watermark"


def load(path):
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


if mode == "update":
    rec = load(Path(record_arg))
    if rec is None:
        print("unreadable clean done record", file=sys.stderr)
        sys.exit(1)
    items = [(sort_key(rec), rec)]
else:
    items = []
    if done_root.is_dir():
        for path in sorted(done_root.rglob("*.json")):
            if "_watermark" in path.parts:
                continue
            if not path.name.startswith(("done.", "empty.", "skip.")):
                continue
            rec = load(path)
            if rec is not None:
                items.append((sort_key(rec), rec))
    items.sort(key=lambda pair: pair[0])  # last finished unit wins latest_*
    if wm_root.is_dir():
        for path in wm_root.glob("*/*.json"):
            path.unlink()

state = {}
touched = set()
if mode == "update" and wm_root.is_dir():
    for path in wm_root.glob("*/*.json"):
        wm = load(path)
        if not wm:
            continue
        ct = str(wm.get("clean_type") or "")
        src = str(wm.get("source") or "")
        if ct and src:
            state[(ct, src)] = wm

for _, rec in items:
    source = str(rec.get("source") or "")
    outputs = rec.get("outputs") or []
    if not source or not outputs:
        if mode == "update":
            print("clean done record has no source or outputs", file=sys.stderr)
            sys.exit(1)
        continue

    rows_by_type = {}
    for entry in outputs:
        if not isinstance(entry, dict):
            continue
        ct = str(entry.get("clean_type") or "")
        if ct:
            rows_by_type[ct] = max(rows_by_type.get(ct, 0), int(entry.get("rows") or 0))
    if not rows_by_type:
        if mode == "update":
            print("clean done record has no clean_type outputs", file=sys.stderr)
            sys.exit(1)
        continue

    date_key = str(rec.get("date_key") or "")
    unit = str(rec.get("unit") or "")
    finished_at = str(rec.get("finished_at") or now)

    for ct, rows in rows_by_type.items():
        key = (ct, source)
        wm = state.setdefault(key, {
            "clean_type": ct,
            "source": source,
            "latest_date_key": "",
            "latest_unit": "",
            "latest_finished_at": "",
            "latest_rows": 0,
            "total_done": 0,
            "updated_at": now,
        })
        wm.update({
            "latest_date_key": date_key or wm.get("latest_date_key", ""),
            "latest_unit": unit or wm.get("latest_unit", ""),
            "latest_finished_at": finished_at or wm.get("latest_finished_at", ""),
            "latest_rows": rows,
            "total_done": int(wm.get("total_done") or 0) + 1,
            "updated_at": now,
        })
        touched.add(key)

for key in (touched if mode == "update" else set(state)):
    ct, src = key
    wm = state[key]
    wm_path = wm_root / ct / f"{src}.json"
    wm_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = wm_path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(wm, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    os.replace(tmp, wm_path)

if mode == "rebuild":
    print(f"units={len(items)} watermarks={len(state)}")
PYEOF
}

dfx::watermark::update() {  # <record_abs> <root> <now>
  dfx::watermark::python update "$2" "$3" "$1"
}

dfx::watermark::rebuild() {  # <root> <now>
  dfx::watermark::python rebuild "$1" "$2"
}
