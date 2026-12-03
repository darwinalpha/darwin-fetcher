#tests/fakes/failing_adapter.py
"""Offline adapter whose collection always raises a data error.

Used to assert the fetch tier surfaces adapter failures on stderr (the error
message otherwise only reaches the sidecar manifest).
"""

from __future__ import annotations

from typing import Any, Dict

import pandas as pd
from darwin_collector.adapters.base import BaseAdapter
from darwin_collector.exceptions import AdapterDataError


class FailingAdapter(BaseAdapter):
    """Raises ``AdapterDataError`` on the first ``collect_once``."""

    def get_source_name(self) -> str:
        return "baostock"

    def ensure_ready(self, credentials: Dict[str, Any] | None = None) -> None:
        self._initialized = True
        self._available = True

    def collect_once(self, method: str, **kwargs: Any) -> pd.DataFrame:
        raise AdapterDataError(
            "simulated collect failure", source="baostock", method=method
        )
