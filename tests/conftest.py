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
