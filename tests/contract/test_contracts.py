#tests/contract/test_contracts.py
"""Contract tests: public API, encoding and packaging basics."""

from __future__ import annotations

from pathlib import Path

import darwin_fetcher

ROOT = Path(__file__).resolve().parents[2]


def test_public_api():
    assert darwin_fetcher.__version__ == "0.1.0"
    assert darwin_fetcher.CONFIG_DIR.is_dir()
    assert (darwin_fetcher.SHARE_DIR / "fetch.py").is_file()


def test_cli_args_use_kebab_case():
    """Every public CLI parameter must use '-' rather than '_'."""
    from darwin_fetcher import config

    for name in config.cli_args():
        assert "_" not in name, name


def test_cli_accepts_dry_run_and_list_types():
    from darwin_fetcher.share.fetch import build_app

    assert build_app().run(["--help"]).outcome == "help"

    result = build_app().run(["--source", "baostock", "--list-types"])
    assert result.success
    assert result.data["list-types"] is True

    result = build_app().run(
        [
            "--source", "baostock",
            "--type", "stock_daily",
            "--date", "2026-11-27",
            "--dry-run",
        ]
    )
    assert result.success
    assert result.data["dry-run"] is True


def test_config_files_shipped():
    config = darwin_fetcher.CONFIG_DIR
    for relative in (
        "app.json",
        "fetcher.json",
        "adapter.json",
        "adapters/baostock.json",
        "adapters/massive.json",
        "adapters/finzdata.json",
        "adapters/yfinance.json",
    ):
        assert (config / relative).is_file(), relative


def test_utf8_lf_source_files():
    """All tracked source/docs files must be UTF-8 with LF line endings.

    Hidden directories (dot-prefixed) are scratch space (probes, pytest
    basetemp) and are excluded -- their runtime-generated files carry
    platform line endings by design.
    """
    violations = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        parts = set(path.parts)
        if parts & {".git", ".venv", "__pycache__", ".pytest_cache", "dist", "build"}:
            continue
        if any(part.startswith(".") and part not in {"."} for part in path.parts):
            continue
        if path.suffix not in {".py", ".md", ".json", ".toml", ".sh"}:
            continue
        data = path.read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            violations.append(f"{path}: bad UTF-8")
        if b"\r\n" in data:
            violations.append(f"{path}: CRLF")
    assert not violations, "\n".join(violations)
