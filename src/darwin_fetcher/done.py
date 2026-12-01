"""Done-tier checkpoint records.

Path layout (stage-scoped, mirrors the raw data tree)::

    data/done/{stage}/{source}/{type}/{date_key}/{prefix}{filename}.json

Prefixes are mutually exclusive per task unit (user decision 2026-12-01):

- ``done.{filename}.json``   success with data
- ``empty.{filename}.json``  success with an empty result
- ``fail.{filename}.json``   failure, retryable by the shell tier
- ``skip.{filename}.json``   permanent skip (below mindate, unsupported)

``done`` / ``empty`` / ``skip`` mean the unit is processed; ``fail`` does not.
Records are written by the Python tier (they embed manifest fields the shell
tier cannot reconstruct); the future shell wrapper only reads them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .constants import (
    DONE_ALL_PREFIXES,
    DONE_PREFIX_DONE,
    DONE_PREFIX_EMPTY,
    DONE_PREFIX_FAIL,
    DONE_PREFIX_SKIP,
    EXIT_EXISTS,
    EXIT_OK,
    EXIT_SKIP,
)
from .writer import atomic_write_json


def done_base_path(
    root: Path,
    *,
    stage: str = "",
    source: str,
    ftype: str,
    date_key: str,
    filename: str,
    done_dir: str = "data/done",
) -> Path:
    """Return the prefix-free unit path for one task unit.

    ``date_key`` is the last segment of the rendered raw ``path_dir``
    (``{date_c}`` for daily/single/meta, ``{start}_{end}`` for hist), so the
    done tree stays isomorphic to the raw tree. ``stage`` may be empty when
    ``done_dir`` already includes the stage segment (e.g. a per-stage
    ``fetcher.storage.done_dir = "data/done/fetch"`` setting); empty segments
    are dropped.
    """
    parts: List[Any] = [Path(root), done_dir, stage, source, ftype, date_key, filename]
    return Path(*[p for p in parts if p])


def prefixed(base: Path, prefix: str) -> Path:
    """Return the checkpoint path for ``base`` under ``prefix``."""
    return base.with_name(f"{prefix}{base.name}.json")


def clear_unit(base: Path) -> None:
    """Delete every checkpoint variant of one unit (mutual exclusion)."""
    for prefix in DONE_ALL_PREFIXES:
        path = prefixed(base, prefix)
        if path.is_file():
            path.unlink()


def is_processed(base: Path) -> bool:
    """True when done/empty/skip exists, i.e. the unit needs no retry."""
    for prefix in (DONE_PREFIX_DONE, DONE_PREFIX_EMPTY, DONE_PREFIX_SKIP):
        if prefixed(base, prefix).is_file():
            return True
    return False


def prefix_for_exit_code(exit_code: int, *, rows: int = 0) -> Optional[str]:
    """Map a fetch-stage exit code to a checkpoint prefix.

    ``EXIT_EXISTS`` maps to ``done.`` as an idempotent backfill: the parquet
    already exists from an earlier run, so the unit is complete even though
    the checkpoint record was missing. ``EXIT_INTERRUPTED`` returns ``None`` —
    an interruption is neither success nor a retryable failure.
    """
    if exit_code == EXIT_OK:
        return DONE_PREFIX_EMPTY if rows == 0 else DONE_PREFIX_DONE
    if exit_code == EXIT_SKIP:
        return DONE_PREFIX_SKIP
    if exit_code == EXIT_EXISTS:
        return DONE_PREFIX_DONE
    if exit_code in (1, 2, 3, 4, 7):
        return DONE_PREFIX_FAIL
    return None  # 130 and anything unmapped: leave no checkpoint


def write_unit_record(
    base: Path,
    prefix: str,
    payload: Dict[str, Any],
    *,
    manifest_path: Optional[Path] = None,
) -> Path:
    """Write one checkpoint record, replacing any sibling variant first.

    When ``manifest_path`` exists its fields are reused so the checkpoint and
    the manifest tell the same story; ``stage``/``unit`` are stamped on top.
    """
    record: Dict[str, Any] = dict(payload)
    if manifest_path is not None and Path(manifest_path).is_file():
        try:
            stored = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                record = {**stored, **record}
        except (OSError, json.JSONDecodeError):
            pass
    target = prefixed(base, prefix)
    clear_unit(base)
    atomic_write_json(target, record)
    return target


__all__ = [
    "done_base_path",
    "prefixed",
    "clear_unit",
    "is_processed",
    "prefix_for_exit_code",
    "write_unit_record",
]
