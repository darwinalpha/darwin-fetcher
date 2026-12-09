"""Local-file adapter.

Reads one parquet member from a configured Tushare archive package without
extracting the rest of the tar.gz. The root directory is supplied through the
``base_dir`` credential (populated from ``TUFILE_DATA_DIR``); reader names are
a fixed whitelist so config can never import arbitrary code.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import pandas as pd

from darwin_collector import AdapterDataError, PaginationMode
from darwin_collector.adapters import BaseAdapter

__all__ = ["TufileAdapter"]


def _resolve_under(base: Path, relative: Any) -> Path:
    """Resolve ``relative`` strictly inside ``base``."""
    raw = str(relative)
    if not raw:
        raise AdapterDataError("tufile 路径为空", source="tufile")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise AdapterDataError(f"tufile 路径必须相对主目录: {raw}", source="tufile")
    target = (base / candidate).resolve()
    if target != base and base not in target.parents:
        raise AdapterDataError(f"tufile 路径越界: {raw}", source="tufile")
    if not target.is_file():
        raise AdapterDataError(f"tufile 文件不存在: {raw}", source="tufile")
    return target


def _normalize_member(member: Any) -> str:
    """Normalize a tar member name, rejecting traversal and absolute paths."""
    raw = str(member).replace("\\", "/")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or ".." in parts or raw.startswith("/"):
        raise AdapterDataError(f"tufile member 路径非法: {raw}", source="tufile")
    return "/".join(parts)


def _read_parquet_file(base: Path, *, path: Any, **_: Any) -> pd.DataFrame:
    """Read a plain parquet file below ``base``."""
    return pd.read_parquet(_resolve_under(base, path))


def _read_parquet_in_tar(base: Path, *, archive: Any, member: Any, **_: Any) -> pd.DataFrame:
    """Read one parquet member and stop scanning the tar at that member.

    No files are extracted to disk. The tar stream is scanned until the exact
    member is found; only that member is opened via ``extractfile``, read into
    memory and handed to pandas.
    """
    archive_path = _resolve_under(base, archive)
    wanted = _normalize_member(member)
    with tarfile.open(archive_path, "r:gz") as tf:
        for info in tf:
            if _normalize_member(info.name) != wanted or not info.isfile():
                continue
            handle = tf.extractfile(info)
            if handle is None:
                break
            return pd.read_parquet(io.BytesIO(handle.read()))
    raise AdapterDataError(
        f"tufile member 不存在: {wanted} (archive={archive})",
        source="tufile",
    )


_READERS: Dict[str, Callable[..., pd.DataFrame]] = {
    "parquet_file": _read_parquet_file,
    "parquet_in_tar": _read_parquet_in_tar,
}


class TufileAdapter(BaseAdapter):
    pagination_mode = PaginationMode.NONE

    def __init__(self) -> None:
        super().__init__()
        self._base_dir: Optional[Path] = None

    def get_source_name(self) -> str:
        return "tufile"

    def ensure_ready(self, credentials: Optional[Dict[str, Any]] = None) -> None:
        if self._initialized:
            return
        raw = (credentials or {}).get("base_dir")
        if not raw:
            raise AdapterDataError(
                "tufile 缺少数据目录: 请设置环境变量 TUFILE_DATA_DIR",
                source="tufile",
            )
        base = Path(str(raw)).expanduser().resolve()
        if not base.is_dir():
            raise AdapterDataError(f"tufile 数据目录不存在: {base}", source="tufile")
        self._base_dir = base
        self._initialized = True
        self._available = True

    def close(self) -> None:
        self._base_dir = None
        super().close()

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        if not self._initialized or self._base_dir is None:
            raise AdapterDataError("tufile 未初始化", source="tufile", method=method)
        reader = _READERS.get(method)
        if reader is None:
            raise AdapterDataError(
                f"tufile 读取函数不存在: {method}", source="tufile", method=method
            )
        try:
            data = reader(self._base_dir, **kwargs)
        except AdapterDataError:
            raise
        except Exception as exc:
            raise self._to_adapter_error(method, exc) from exc
        return self._to_dataframe(data)

    def _to_adapter_error(self, method: str, exc: Exception) -> Exception:
        return AdapterDataError(
            f"tufile 读取失败 ({method}): {exc}",
            source="tufile",
            method=method,
        )
