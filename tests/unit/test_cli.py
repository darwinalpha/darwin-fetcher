#tests/unit/test_cli.py
"""Unit tests for the console-script wiring (``darwin-fetch`` / ``darwin-clean``).

The entry points are declared in ``pyproject.toml``; these tests pin the
behaviour that has to hold for the per-unit shell wrappers: the CLI must build
from the current ``share.*:main`` modules, and ``--source`` help must follow the
configured source list instead of a hardcoded enumeration.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from darwin_fetcher import config
from darwin_fetcher.share import clean as clean_cli
from darwin_fetcher.share import fetch as fetch_cli

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def _entry_points() -> dict:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return data["project"]["scripts"]


def test_console_scripts_point_at_share_modules():
    """A stale entry point (the removed ``darwin_fetcher.cli``) breaks the
    wrappers, which treat any CLI failure as "cannot resolve clean mapping"."""
    scripts = _entry_points()
    assert scripts["darwin-fetch"] == "darwin_fetcher.share.fetch:main"
    assert scripts["darwin-clean"] == "darwin_fetcher.share.clean:main"


def test_entry_point_targets_are_callable():
    assert callable(fetch_cli.main)
    assert callable(clean_cli.main)


def test_source_help_lists_every_configured_source(capsys):
    result = fetch_cli.build_app().run(["--help"])
    assert result.outcome == "help"
    out = capsys.readouterr().out
    for name in config.sources():
        assert name in out, f"source {name} missing from --source help"


def test_source_help_renders_single_and_multi():
    assert fetch_cli._source_help([]) == "Data source"
    assert fetch_cli._source_help(["fuyao"]) == "Data source: fuyao"
    assert fetch_cli._source_help(["a", "b"]) == "Data source: a, or b"


def test_cli_args_does_not_mutate_loaded_config():
    before = config.cli_args()["source"]["help"]
    fetch_cli._cli_args()["source"]["help"] = "mutated"
    assert config.cli_args()["source"]["help"] == before
