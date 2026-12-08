#!/usr/bin/env python
"""Print darwin-fetcher's resolved configuration.

Ported from old-fetch/scripts/utils/dump_clean_config.py. Unlike a raw
``json.load``, this goes through darwin-config so ``import`` / ``mount`` /
``merge`` / ``${root.*}`` / ``${VAR:default}`` are all materialised.

Typical uses::

    python scripts/utils/dump_config.py storage
    python scripts/utils/dump_config.py --pretty selector.storage
    python scripts/utils/dump_config.py --export --root /path/to/project

``--export`` emits POSIX shell assignments for the paths the batch scripts
need. It is the single bridge from app config to bash defaults; explicit
exported variables still win at the bash layer.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any, Dict

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from darwin_config import get_config  # noqa: E402

from darwin_fetcher import config as dfx_config  # noqa: E402

# Ordered so shell output is stable and easy to diff.
_EXPORT_KEYS = (
    "DFX_DATA_DIR",
    "DFX_DONE_ROOT",
    "DFX_RUN_DIR",
    "DFX_LOG_DIR",
    "DFX_RUN_TMP",
    "DFX_EVENT_QUEUE_DIR",
    "DFX_LOCK_DIR",
    "DFX_WORKER_DIR",
    "DFX_FETCH_BASE_DIR",
    "DFX_DONE_DIR",
    "DFX_CLEAN_BASE_DIR",
    "DFX_CLEAN_DONE_DIR",
    "DFX_SELECT_BASE_DIR",
    "DFX_SELECT_DONE_DIR",
    "DFX_CACHE_BASE_DIR",
    "DFX_DERIVE_DONE_DIR",
)


def _resolve(root: Path, value: Any) -> Path:
    path = Path(str(value))
    return path if path.is_absolute() else root / path


def _required(getter, key: str) -> str:
    value = getter(key)
    if not value:
        raise ValueError(f"missing configuration: {key}")
    return str(value)


def export_map(root: Path, getter=get_config) -> Dict[str, str]:
    """Return shell variable -> absolute path for every orchestration path."""
    data = _required(getter, "storage.data")
    done_root = _required(getter, "storage.done_root")
    derive_done = _resolve(root, done_root) / "derive"

    raw = {
        "DFX_DATA_DIR": data,
        "DFX_DONE_ROOT": done_root,
        "DFX_RUN_DIR": _required(getter, "storage.run"),
        "DFX_LOG_DIR": _required(getter, "storage.logs"),
        "DFX_RUN_TMP": _required(getter, "storage.tmp"),
        "DFX_EVENT_QUEUE_DIR": _required(getter, "storage.queue"),
        "DFX_LOCK_DIR": _required(getter, "storage.locks"),
        "DFX_WORKER_DIR": _required(getter, "storage.worker"),
        "DFX_FETCH_BASE_DIR": _required(getter, "fetcher.storage.base_dir"),
        "DFX_DONE_DIR": _required(getter, "fetcher.storage.done_dir"),
        "DFX_CLEAN_BASE_DIR": _required(getter, "cleaner.storage.base_dir"),
        "DFX_CLEAN_DONE_DIR": _required(getter, "cleaner.storage.done_dir"),
        "DFX_SELECT_BASE_DIR": _required(getter, "selector.storage.base_dir"),
        "DFX_SELECT_DONE_DIR": _required(getter, "selector.storage.done_dir"),
        "DFX_CACHE_BASE_DIR": _required(getter, "selector.storage.cache_dir"),
        "DFX_DERIVE_DONE_DIR": str(derive_done),
    }
    return {key: str(_resolve(root, raw[key])) for key in _EXPORT_KEYS}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="?", default="")
    parser.add_argument("--root", default=".", help="project root for relative paths")
    parser.add_argument("--export", action="store_true", help="emit shell assignments")
    parser.add_argument("--pretty", action="store_true", help="indent JSON output")
    parser.add_argument("--sort", action="store_true", help="sort JSON keys")
    args = parser.parse_args()

    try:
        dfx_config.load_config()
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"config load failed: {exc}", file=sys.stderr)
        return 2

    if args.export:
        try:
            values = export_map(Path(args.root).resolve())
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print(f"config export failed: {exc}", file=sys.stderr)
            return 2
        for key in _EXPORT_KEYS:
            print(f"{key}={shlex.quote(values[key])}")
        return 0

    try:
        cfg = get_config(args.prefix) if args.prefix else get_config()
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"get_config failed: {exc}", file=sys.stderr)
        return 2
    if cfg is None or cfg == {}:
        print(f"empty config: prefix={args.prefix!r}", file=sys.stderr)
        return 3
    print(
        json.dumps(
            cfg,
            indent=2 if args.pretty else None,
            ensure_ascii=False,
            sort_keys=args.sort,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
