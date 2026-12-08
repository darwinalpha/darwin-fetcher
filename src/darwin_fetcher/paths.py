#src/darwin_fetcher/paths.py
"""Path resolution for the fetch data tree.

Single source of truth for where raw data files and manifests live. Shared
by the fetch stage and, later, the clean/select/derive/load wrappers -- every
tier must agree on these layouts, so the rendering rules live in one module
instead of being copied around. Done-tier checkpoint paths are derived by the
shell wrapper from the manifest's own path and name (see docs/done-contract);
the manifest itself stores no path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import config
from .constants import MANIFEST_SUFFIX
from .errors import ConfigError
from .request import render_template


def manifest_path_for(data_path: Path) -> Path:
    """Return the sibling manifest path for a raw data file."""
    return data_path.with_name(data_path.name + MANIFEST_SUFFIX)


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
        base_dir = config.setting("fetcher.storage.base_dir")
        if not base_dir:
            raise ConfigError("fetcher.storage.base_dir is not configured")
        path_dir = render_template(type_config.get("path_dir", "{type}/{year}"), params)
        filename = render_template(type_config.get("filename", "{date_c}"), params)
        data_path = root / str(base_dir) / str(path_dir) / f"{filename}.parquet"

    if manifest:
        manifest_path = Path(manifest)
        if not manifest_path.is_absolute():
            manifest_path = root / manifest_path
    else:
        manifest_path = manifest_path_for(data_path)
    return data_path, manifest_path


__all__ = ["manifest_path_for", "resolve_paths"]
