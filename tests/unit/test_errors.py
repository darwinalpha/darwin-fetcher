#tests/unit/test_errors.py
"""Unit tests for exception -> exit-code mapping."""

from __future__ import annotations

from darwin_fetcher.constants import (
    EXIT_AUTH,
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_EXISTS,
    EXIT_RETRYABLE,
    EXIT_SKIP,
)
from darwin_fetcher.errors import (
    AuthError,
    ConfigError,
    ExistsError,
    RetryableError,
    SkipError,
    exit_code_for_exception,
)


class AdapterRateLimitError(Exception):
    pass


class AdapterNetworkError(Exception):
    pass


class AdapterAuthError(Exception):
    pass


class AdapterNotRegisteredError(Exception):
    pass


class AdapterDataError(Exception):
    pass


def test_fetch_error_exit_codes():
    assert exit_code_for_exception(ConfigError()) == EXIT_CONFIG
    assert exit_code_for_exception(SkipError()) == EXIT_SKIP
    assert exit_code_for_exception(ExistsError()) == EXIT_EXISTS
    assert exit_code_for_exception(AuthError()) == EXIT_AUTH
    assert exit_code_for_exception(RetryableError()) == EXIT_RETRYABLE


def test_collector_exceptions_by_name():
    assert exit_code_for_exception(AdapterRateLimitError()) == EXIT_RETRYABLE
    assert exit_code_for_exception(AdapterNetworkError()) == EXIT_RETRYABLE
    assert exit_code_for_exception(AdapterAuthError()) == EXIT_AUTH
    assert exit_code_for_exception(AdapterNotRegisteredError()) == EXIT_CONFIG
    assert exit_code_for_exception(AdapterDataError()) == EXIT_ERROR
    assert exit_code_for_exception(ValueError()) == EXIT_ERROR
