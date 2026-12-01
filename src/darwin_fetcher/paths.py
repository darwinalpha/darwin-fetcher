"""Path resolution for the fetch data tree.

Single source of truth for where raw data files, manifests and done-tier
checkpoints live. Shared by the fetch stage and, later, the clean/select/
derive/load wrappers -- every tier must agree on these layouts, so the
rendering rules live in one module instead of being copied around.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import config_loader
from .constants import MANIFEST_SUFFIX
from .request import render_template


def manifest_path_for(data_path: Path) -> Path:
    """Return the sibling manifest path for a raw data file."""
    return data_path.with_name(data_path.name + MANIFEST_SUFFIX)


def date_key_of(data_path: Path) -> str:
    """Return the done-tier ``date_key`` for a raw data file.

    The key is the last segment of the rendered raw ``path_dir``
    (``{date_c}`` for daily/single/meta, ``{start}_{end}`` for hist), so the
    done tree stays isomorphic to the raw tree.
    """
    return data_path.parent.name


def resolve_paths(
    *,
    params: Dict[str, Any],
    type_config: Dict[str, Any],
    root: Path,
    outfile: Optional[str],
    manifest: Optional[str],
) -> Tuple[Path, Path]:
    """Resolve parquet and manifest paths from config templates."""
    if outfile:
        data_path = Path(outfile)
        if not data_path.is_absolute():
            data_path = root / data_path
    else:
        raw_dir = config_loader.setting("fetcher.storage.raw_dir", "data/raw")
        path_dir = render_template(type_config.get("path_dir", "{type}/{year}"), params)
        filename = render_template(type_config.get("filename", "{date_c}"), params)
        data_path = root / str(raw_dir) / str(path_dir) / f"{filename}.parquet"

    if manifest:
        manifest_path = Path(manifest)
        if not manifest_path.is_absolute():
            manifest_path = root / manifest_path
    else:
        manifest_path = manifest_path_for(data_path)
    return data_path, manifest_path


__all__ = ["date_key_of", "manifest_path_for", "resolve_paths"]
