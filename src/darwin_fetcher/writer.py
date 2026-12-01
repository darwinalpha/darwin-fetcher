"""Atomic parquet + manifest writer.

Manifest keeps a flat field contract so existing readers keep working;
a ``schema_version`` field is added as a forward-compatibility anchor.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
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

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return path.as_posix()

    def manifest(
        self,
        *,
        data_path: Optional[Path],
        status: str,
        exit_code: int,
        rows: int,
        columns: List[str],
        started_at: datetime,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build the manifest dict with the flat field set."""
        finished = datetime.now(timezone.utc)
        manifest: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "run_id": uuid4().hex,
            "status": status,
            "exit_code": exit_code,
            "rows": rows,
            "columns": columns,
            "data_path": self._relative(data_path) if data_path else "",
            "data_hash": "",
            "data_size_bytes": 0,
            "started_at": started_at.isoformat(),
            "finished_at": finished.isoformat(),
            "duration_seconds": (finished - started_at).total_seconds(),
            "error": error or "",
        }
        if data_path is not None and data_path.is_file():
            import hashlib

            payload = data_path.read_bytes()
            manifest["data_hash"] = "sha256:" + hashlib.sha256(payload).hexdigest()
            manifest["data_size_bytes"] = len(payload)
        return manifest

    def write(
        self,
        frame: pd.DataFrame,
        *,
        data_path: Path,
        manifest_path: Optional[Path] = None,
        started_at: Optional[datetime] = None,
        overwrite: bool = False,
        dry_run: bool = False,
        csv: bool = False,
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

        # Atomic parquet write via a temporary file in the same directory.
        tmp = data_path.with_name(f"{data_path.name}.tmp.{os.getpid()}")
        try:
            frame.to_parquet(tmp, compression="zstd", index=False)
            if csv:
                tmp_csv = data_path.with_suffix(".csv.tmp")
                frame.to_csv(tmp_csv, index=False, encoding="utf-8")
                os.replace(tmp_csv, data_path.with_suffix(".csv"))
            os.replace(tmp, data_path)
        finally:
            if tmp.exists():
                tmp.unlink()

        payload = self.manifest(
            data_path=data_path,
            status="empty" if empty else "success",
            exit_code=0,
            rows=rows,
            columns=columns,
            started_at=started,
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
        error: Optional[str] = None,
        data_path: Optional[Path] = None,
    ) -> None:
        """Write a failure/skip manifest even when no data was written."""
        payload = self.manifest(
            data_path=data_path,
            status=status,
            exit_code=exit_code,
            rows=0,
            columns=[],
            started_at=started_at,
            error=error,
        )
        self._write_manifest(Path(manifest_path), payload)

    @staticmethod
    def _write_manifest(path: Path, payload: Dict[str, Any]) -> None:
        atomic_write_json(path, payload)


__all__ = ["Writer", "WriteResult", "atomic_write_json"]
