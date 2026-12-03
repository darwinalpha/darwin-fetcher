#src/darwin_fetcher/__init__.py
"""darwin-fetcher: library-based fetch-stage application.

The package ships its configuration tree (``config/``) and shell scripts
(``share/``) as package data, following the uv_build src-layout convention.
"""

from .constants import CONFIG_DIR, SHARE_DIR

__version__ = "0.1.0"

__all__ = ["__version__", "CONFIG_DIR", "SHARE_DIR"]


def share_path(name: str):
    """Return the path of a script shipped under ``share/``.

    Args:
        name: script filename, e.g. ``fetch_wrapper.sh``. Nested paths such as
            ``lib/common.sh`` are supported.
    """
    return SHARE_DIR / name
