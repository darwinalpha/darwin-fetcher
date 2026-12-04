"""End-to-end Massive collection through AdapterManager with a fake HTTP layer."""

import json
import urllib.request

from darwin_collector import AdapterManager, CollectRequest, Policies
from darwin_fetcher.adapters.massive import MassiveAdapter
from darwin_collector.policies import RateLimitPolicy


class FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(
            {
                "status": "OK",
                "count": 1,
                "results": [{"T": "AAPL", "o": 1.0, "c": 2.0}],
            }
        ).encode("utf-8")


def test_manager_collect_massive(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request.full_url)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    manager = AdapterManager()
    manager.register("massive", MassiveAdapter)
    request = CollectRequest(
        source="massive",
        method="grouped",
        params={"date": "2026-11-27"},
        credentials={"api_key": "test_key"},
        policies=Policies(rate_limit=RateLimitPolicy(interval_ms=0)),
    )

    result = manager.collect(request)

    assert result.source == "massive"
    assert result.method == "grouped"
    assert result.row_count == 1
    assert result.to_dataframe()["T"].tolist() == ["AAPL"]
    assert len(calls) == 1
    assert "adjusted=false" in calls[0]
    manager.close()
