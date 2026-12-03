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
    EXIT_UNSUPPORTED,
)


class FetchError(Exception):
    """Base class for all fetcher errors."""

    exit_code: int = EXIT_ERROR


class ConfigError(FetchError):
    """Invalid configuration, arguments or unrendered template."""

    exit_code = EXIT_CONFIG


class UnsupportedError(FetchError):
    """Unsupported source or type."""

    exit_code = EXIT_UNSUPPORTED


class SkipError(FetchError):
    """Date below mindate or a permanent skip."""

    exit_code = EXIT_SKIP


class ExistsError(FetchError):
    """Target file exists and --overwrite was not requested."""

    exit_code = EXIT_EXISTS


class AuthError(FetchError):
    """Credential failure (baostock needs no token; kept for completeness)."""

    exit_code = EXIT_AUTH


class RetryableError(FetchError):
    """Network or rate-limit failure; safe for the shell tier to retry."""

    exit_code = EXIT_RETRYABLE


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
    "UnsupportedError",
    "SkipError",
    "ExistsError",
    "AuthError",
    "RetryableError",
    "exit_code_for_exception",
]
