#src/darwin_fetcher/writer.py
"""Atomic parquet + manifest writer.

Manifest keeps a flat field contract so existing readers keep working;
a ``schema_version`` field is added as a forward-compatibility anchor.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

import pandas as pd

from .constants import MANIFEST_SUFFIX, SCHEMA_VERSION


def atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Atomically write a JSON object as UTF-8 + LF.

    Shared by the manifest writer and the done-tier checkpoint records so
    both stay crash-safe under the same contract.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def write_parquet_atomic(
    frame: pd.DataFrame,
    path: Path,
    *,
    csv: bool = False,
    mkdir: bool = True,
    compression: str = "zstd",
) -> Path:
    """Write ``frame`` to ``path`` through a sibling temp file, then rename.

    The one place the pipeline lands parquet: the fetch writer (raw) and the
    select/derive tiers (merged output) share it, so a half-written file can
    never be observed by a reader -- a reader either sees the previous file
    or the complete new one.

    Args:
        frame: data to persist.
        path: target parquet path.
        csv: also write ``<stem>.csv`` beside it (both renamed atomically).
        mkdir: create ``path.parent`` (select owns its directory and passes
            False to surface a bad root instead of silently inventing a tree).
        compression: parquet codec; zstd is the pipeline default.
    """
    path = Path(path)
    if mkdir:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        frame.to_parquet(tmp, compression=compression, index=False)
        if csv:
            tmp_csv = path.with_name(f"{path.stem}.csv.tmp.{os.getpid()}")
            try:
                frame.to_csv(tmp_csv, index=False, encoding="utf-8")
                os.replace(tmp_csv, path.with_suffix(".csv"))
            finally:
                if tmp_csv.exists():
                    tmp_csv.unlink()
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def hash_data_file(path: Path) -> tuple[str, int]:
    """Return ``(sha256:digest, byte_size)`` for a data file on disk.

    Kept as a free function so the value is a fact computed by the write
    flow, not by the manifest constructor. ``Writer.manifest`` only receives
    the resulting scalar values and never sees a path.
    """
    payload = Path(path).read_bytes()
    return "sha256:" + hashlib.sha256(payload).hexdigest(), len(payload)


@dataclass
class WriteResult:
    """Outcome of a write operation."""

    data_path: Optional[Path]
    manifest_path: Optional[Path]
    rows: int = 0
    columns: List[str] = field(default_factory=list)
    empty: bool = False


class Writer:
    """Write one DataFrame to parquet and its manifest atomically."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def manifest(
        self,
        *,
        status: str,
        exit_code: int,
        rows: int,
        columns: List[str],
        started_at: datetime,
        params: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        data_hash: str = "",
        data_size_bytes: int = 0,
        display_tz: Optional[tzinfo] = None,
    ) -> Dict[str, Any]:
        """Build the manifest dict with the flat field set.

        Path-free by construction: no path is accepted and none is persisted.
        The manifest lives beside the parquet and derives the data file name
        from its own name, so moving the pair never invalidates the record.
        ``data_hash``/``data_size_bytes`` are facts computed by the write flow
        and passed in as values. ``params`` holds fetch-level arguments only;
        wrapper-level arguments belong in the done record.

        ``display_tz`` localizes the human-facing ``started_at``/``finished_at``
        strings to the type's exchange timezone (e.g. Asia/Shanghai). It never
        changes the instant: ``duration_seconds`` is computed from the original
        UTC-aware datetimes, so swapping display timezone is lossless. Downstream
        checkpoint logic uses the wrapper's own UTC clock, not these strings, so
        localization cannot affect gating. Defaults to None (UTC) for stages that
        span multiple exchanges (clean/select/derive).
        """
        finished = datetime.now(timezone.utc)
        shown_started = started_at.astimezone(display_tz) if display_tz else started_at
        shown_finished = finished.astimezone(display_tz) if display_tz else finished
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": uuid4().hex,
            "status": status,
            "exit_code": exit_code,
            "rows": rows,
            "columns": columns,
            "params": dict(params or {}),
            "data_hash": data_hash,
            "data_size_bytes": data_size_bytes,
            "started_at": shown_started.isoformat(),
            "finished_at": shown_finished.isoformat(),
            "duration_seconds": (finished - started_at).total_seconds(),
            "error": error or "",
        }

    def write(
        self,
        frame: pd.DataFrame,
        *,
        data_path: Path,
        manifest_path: Optional[Path] = None,
        started_at: Optional[datetime] = None,
        params: Optional[Dict[str, Any]] = None,
        overwrite: bool = False,
        dry_run: bool = False,
        csv: bool = False,
        display_tz: Optional[tzinfo] = None,
    ) -> WriteResult:
        """Write parquet + manifest. Dry-run skips all disk writes."""
        started = started_at or datetime.now(timezone.utc)
        data_path = Path(data_path)
        if manifest_path is None:
            manifest_path = data_path.with_name(data_path.name + MANIFEST_SUFFIX)
        manifest_path = Path(manifest_path)

        # Parquet is written with index=False, so a meaningful row index
        # (e.g. yfinance's DatetimeIndex) must be promoted to a column first,
        # otherwise its information is lost. Default RangeIndex frames are
        # left untouched, so existing flat-field sources keep their contract.
        if not isinstance(frame.index, pd.RangeIndex) or frame.index.name is not None:
            frame = frame.reset_index()

        # Some sources (e.g. yfinance financial statements) use Timestamp
        # column labels. Normalize to strings so parquet and the JSON manifest
        # agree and the manifest stays JSON-serializable.
        if not all(isinstance(c, str) for c in frame.columns):
            frame = frame.rename(columns={c: str(c) for c in frame.columns})

        columns = list(frame.columns)
        rows = int(len(frame))
        empty = rows == 0

        if dry_run:
            return WriteResult(None, None, rows, columns, empty)

        data_path.parent.mkdir(parents=True, exist_ok=True)
        if data_path.exists() and not overwrite:
            # Caller normally pre-checks; keep this guard for direct use.
            raise FileExistsError(str(data_path))

        write_parquet_atomic(frame, data_path, csv=csv, mkdir=False)

        data_hash, data_size_bytes = hash_data_file(data_path)
        payload = self.manifest(
            status="empty" if empty else "success",
            exit_code=0,
            rows=rows,
            columns=columns,
            started_at=started,
            params=params,
            data_hash=data_hash,
            data_size_bytes=data_size_bytes,
            display_tz=display_tz,
        )
        self._write_manifest(manifest_path, payload)
        return WriteResult(data_path, manifest_path, rows, columns, empty)

    def write_manifest_only(
        self,
        *,
        manifest_path: Path,
        status: str,
        exit_code: int,
        started_at: datetime,
        params: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        display_tz: Optional[tzinfo] = None,
    ) -> None:
        """Write a failure/skip manifest even when no data was written."""
        payload = self.manifest(
            status=status,
            exit_code=exit_code,
            rows=0,
            columns=[],
            started_at=started_at,
            params=params,
            error=error,
            display_tz=display_tz,
        )
        self._write_manifest(Path(manifest_path), payload)

    @staticmethod
    def _write_manifest(path: Path, payload: Dict[str, Any]) -> None:
        atomic_write_json(path, payload)


__all__ = ["Writer", "WriteResult", "atomic_write_json", "hash_data_file"]
