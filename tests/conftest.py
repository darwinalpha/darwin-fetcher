#tests/conftest.py
"""Shared pytest fixtures for darwin-fetcher tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from darwin_fetcher import config  # noqa: E402


@pytest.fixture(autouse=True)
def loaded_config():
    """Load the package configuration before every test."""
    config.load_config()
    yield


@pytest.fixture(autouse=True)
def isolated_logging():
    """Reset the process-global logging setup after every test.

    darwin-logger owns ``logging.root`` process-wide, and both tier entry
    points configure it. Without this reset a test's file sink (and its
    handler, bound to that test's stderr) would leak into the next test.
    A missing darwin-logger is fine: the lib is optional at runtime.
    """
    yield
    try:
        from darwin_logger import reset_logging
    except Exception:  # noqa: BLE001 - optional dependency
        return
    reset_logging()
