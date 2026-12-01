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

# Checkpoint (done-tier) protocol. Exactly one prefix per task unit;
# done/empty/skip mean "processed", fail means "retryable".
DONE_PREFIX_DONE = "done."
DONE_PREFIX_EMPTY = "empty."
DONE_PREFIX_FAIL = "fail."
DONE_PREFIX_SKIP = "skip."
DONE_PROCESSED_PREFIXES = (DONE_PREFIX_DONE, DONE_PREFIX_EMPTY, DONE_PREFIX_SKIP)
DONE_ALL_PREFIXES = (DONE_PREFIX_DONE, DONE_PREFIX_EMPTY, DONE_PREFIX_FAIL, DONE_PREFIX_SKIP)
DONE_STAGES = ("fetch", "clean", "select", "derive", "load")
DEFAULT_DONE_DIR = "data/done"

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
    "DONE_PREFIX_DONE",
    "DONE_PREFIX_EMPTY",
    "DONE_PREFIX_FAIL",
    "DONE_PREFIX_SKIP",
    "DONE_PROCESSED_PREFIXES",
    "DONE_ALL_PREFIXES",
    "DONE_STAGES",
    "DEFAULT_DONE_DIR",
    "PACKAGE_DIR",
    "CONFIG_DIR",
    "SHARE_DIR",
    "DEFAULT_SOURCE",
    "DEFAULT_TYPE",
    "DEFAULT_ROOT",
]
