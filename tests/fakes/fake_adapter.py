#tests/fakes/fake_adapter.py
"""Fully offline adapter for tests.

darwin-collector's ``fake=True`` still calls ``ensure_ready()`` (which logs in
to baostock). This adapter performs no network I/O at all.
"""

from __future__ import annotations

from typing import Any, Dict

import pandas as pd
from darwin_collector.adapters.base import BaseAdapter


class FakeAdapter(BaseAdapter):
    """Returns a deterministic frame without touching the network."""

    def __init__(self, frame: pd.DataFrame | None = None) -> None:
        super().__init__()
        self.frame = frame if frame is not None else pd.DataFrame(
            [{"date": "2026-11-27", "code": "sh.600000", "close": 10.5}]
        )
        self.calls: list[tuple[str, Dict[str, Any]]] = []

    def get_source_name(self) -> str:
        return "baostock"

    def ensure_ready(self, credentials: Dict[str, Any] | None = None) -> None:
        self._initialized = True
        self._available = True

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        self.calls.append((method, kwargs))
        return self.frame.copy()
