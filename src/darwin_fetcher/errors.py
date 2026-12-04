#src/darwin_fetcher/errors.py
"""Exceptions and their exit-code mapping.

The mapping follows the fetch-stage exit-code protocol so that the future shell
tier (fetch_wrapper.sh / fetch_batch.sh) can consume this tier unchanged.
"""

from __future__ import annotations

from .constants import (
    EXIT_AUTH,
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_EXISTS,
    EXIT_RETRYABLE,
    EXIT_SKIP,
)


class FetchError(Exception):
    """Base class for all fetcher errors."""

    exit_code: int = EXIT_ERROR


class ConfigError(FetchError):
    """Invalid configuration, arguments or unrendered template."""

    exit_code = EXIT_CONFIG


class SkipError(FetchError):
    """Date below mindate or a permanent skip."""

    exit_code = EXIT_SKIP


class ExistsError(FetchError):
    """Target file exists and --overwrite was not requested."""

    exit_code = EXIT_EXISTS


def exit_code_for_exception(exc: BaseException) -> int:
    """Map an exception to a fetch-stage exit code.

    Collector exceptions are matched by class name so this module does not
    need to import darwin-collector at module import time.
    """
    if isinstance(exc, FetchError):
        return exc.exit_code
    name = type(exc).__name__
    if name in ("AdapterRateLimitError", "AdapterNetworkError"):
        return EXIT_RETRYABLE
    if name == "AdapterAuthError":
        return EXIT_AUTH
    if name in ("AdapterNotRegisteredError", "MethodNotSupportedError"):
        return EXIT_CONFIG
    if name == "AdapterDataError":
        return EXIT_ERROR
    return EXIT_ERROR


__all__ = [
    "FetchError",
    "ConfigError",
    "SkipError",
    "ExistsError",
    "exit_code_for_exception",
]
