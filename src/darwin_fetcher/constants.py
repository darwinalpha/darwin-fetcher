#src/darwin_fetcher/constants.py
"""Constants shared across the fetch pipeline.

Shared constants across the fetch pipeline. All byte/line encodings are UTF-8
and all generated files use LF endings.
"""

from __future__ import annotations

from pathlib import Path

# Exit-code protocol (shared with the future shell tier).
EXIT_OK = 0  # success or empty result
EXIT_ERROR = 1  # generic / data error
EXIT_CONFIG = 2  # configuration error (invalid args, unrendered template, ...)
EXIT_RETRYABLE = 3  # network / rate-limit error, retryable by the shell tier
EXIT_AUTH = 4  # authentication error
EXIT_SKIP = 5  # date below mindate or permanent skip
EXIT_EXISTS = 6  # target already exists and --overwrite not set
EXIT_UNSUPPORTED = 7  # unsupported source / type
EXIT_INTERRUPTED = 130  # KeyboardInterrupt

SCHEMA_VERSION = "1"
MANIFEST_SUFFIX = ".meta.json"

#: Environment variable carrying the run day (ISO) from the path-resolving
#: process to the fetching process, so both agree on ``{datex_c}`` even when
#: they straddle local midnight. Internal plumbing -- not a CLI argument.
DATEX_ENV = "DFX_DATEX"

PACKAGE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = PACKAGE_DIR / "config"
SHARE_DIR = PACKAGE_DIR / "share"

DEFAULT_SOURCE = "baostock"
DEFAULT_TYPE = "stock_daily"
DEFAULT_ROOT = Path.cwd()

__all__ = [
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_CONFIG",
    "EXIT_RETRYABLE",
    "EXIT_AUTH",
    "EXIT_SKIP",
    "EXIT_EXISTS",
    "EXIT_UNSUPPORTED",
    "EXIT_INTERRUPTED",
    "SCHEMA_VERSION",
    "MANIFEST_SUFFIX",
    "DATEX_ENV",
    "PACKAGE_DIR",
    "CONFIG_DIR",
    "SHARE_DIR",
    "DEFAULT_SOURCE",
    "DEFAULT_TYPE",
    "DEFAULT_ROOT",
]
