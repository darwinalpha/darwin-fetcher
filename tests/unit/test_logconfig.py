#tests/unit/test_logconfig.py
"""Unit tests for the business-logging seam (``darwin_fetcher.logconfig``).

The seam has three jobs worth pinning down:

1. sink resolution must agree with the shell tier, so the batch log and the
   Python child's log are the same file;
2. an absent/optional darwin-logger must degrade, never raise -- the fetch and
   clean tiers are expected to run on a bare checkout;
3. stdout must stay untouched by logging (the wrapper parses it).
"""

from __future__ import annotations

import builtins
import logging

import pytest

from darwin_fetcher import logconfig


@pytest.fixture(autouse=True)
def _reset_logging():
    """Leave the logging state exactly as found.

    darwin-logger owns the root logger process-wide, so a leaked configure
    would change how every later test's records are routed.
    """
    yield
    from darwin_logger import reset_logging

    reset_logging()


# --------------------------------------------------------------- sink resolution


def test_dfx_log_file_wins(tmp_path, monkeypatch):
    """The shell tier's exported file wins over everything else."""
    shared = tmp_path / "batch.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "other.log"))
    assert logconfig.resolve_log_file(tmp_path / "root") == str(shared)


def test_dfx_log_file_empty_means_stderr_only(tmp_path, monkeypatch):
    """An exported-but-empty DFX_LOG_FILE is the shell's --stderr-only signal."""
    monkeypatch.setenv("DFX_LOG_FILE", "")
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "other.log"))
    assert logconfig.resolve_log_file(tmp_path / "root") is None


def test_log_file_is_the_standalone_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("DFX_LOG_FILE", raising=False)
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "own.log"))
    assert logconfig.resolve_log_file(tmp_path / "root") == str(tmp_path / "own.log")


def test_configured_log_dir_is_resolved_against_root(tmp_path, monkeypatch):
    monkeypatch.delenv("DFX_LOG_FILE", raising=False)
    monkeypatch.delenv("LOG_FILE", raising=False)
    monkeypatch.delenv("DFX_RUN_DIR", raising=False)
    expected = str(tmp_path / "root" / "run" / "logs" / "fetch.log")
    assert logconfig.resolve_log_file(tmp_path / "root", "fetch", "run/logs") == expected


def test_no_log_dir_and_no_env_means_stderr_only(tmp_path, monkeypatch):
    monkeypatch.delenv("DFX_LOG_FILE", raising=False)
    monkeypatch.delenv("LOG_FILE", raising=False)
    monkeypatch.delenv("DFX_RUN_DIR", raising=False)
    assert logconfig.resolve_log_file(tmp_path / "root", "fetch") is None


def test_default_sink_honours_dfx_run_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("DFX_LOG_FILE", raising=False)
    monkeypatch.delenv("LOG_FILE", raising=False)
    monkeypatch.setenv("DFX_RUN_DIR", str(tmp_path / "sandbox"))
    expected = str(tmp_path / "sandbox" / "logs" / "fetch.log")
    assert logconfig.resolve_log_file(tmp_path / "root", "fetch") == expected


def test_no_root_means_stderr_only(monkeypatch):
    monkeypatch.delenv("DFX_LOG_FILE", raising=False)
    monkeypatch.delenv("LOG_FILE", raising=False)
    monkeypatch.delenv("DFX_RUN_DIR", raising=False)
    assert logconfig.resolve_log_file(None) is None


# ------------------------------------------------------------------- configure


def test_configure_writes_to_the_env_file_and_leaves_stdout_clean(
    tmp_path, monkeypatch, capsys
):
    """A configured run persists to the shared file; stdout stays empty."""
    shared = tmp_path / "logs" / "fetch.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    config = logconfig.configure_business_logging(component="fetch")
    assert config is not None

    logconfig.get_logger("darwin_fetcher.fetcher").error("FAIL fetch: boom")
    logging.getLogger("darwin_fetcher.fetcher").warning("SKIP fetch: below mindate")

    captured = capsys.readouterr()
    assert captured.out == ""  # logging never touches stdout
    assert "FAIL fetch: boom" in captured.err
    assert "SKIP fetch: below mindate" in captured.err

    body = shared.read_text(encoding="utf-8")
    assert "FAIL fetch: boom" in body
    assert "below mindate" in body


def test_level_is_honoured_from_dfx_log_level(tmp_path, monkeypatch):
    """DFX_LOG_LEVEL (the shell's knob) gates the Python sink too."""
    shared = tmp_path / "logs" / "fetch.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    monkeypatch.setenv("DFX_LOG_LEVEL", "ERROR")
    logconfig.configure_business_logging(component="fetch")

    log = logging.getLogger("darwin_fetcher.fetcher")
    log.info("quiet detail")
    log.error("loud failure")

    body = shared.read_text(encoding="utf-8")
    assert "quiet detail" not in body
    assert "loud failure" in body


def test_configure_returns_without_darwin_logger(tmp_path, monkeypatch):
    """A bare checkout degrades to None instead of raising."""
    monkeypatch.setenv("DFX_LOG_FILE", str(tmp_path / "x.log"))
    real_import = builtins.__import__

    def _fake_import(name, *args, **kwargs):
        if name == "darwin_logger" or name.startswith("darwin_logger."):
            raise ImportError("darwin_logger is not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    assert logconfig.configure_business_logging(component="fetch") is None
    # get_logger must still hand back a usable stdlib logger.
    assert isinstance(logconfig.get_logger("darwin_fetcher.x"), logging.Logger)
    # ensure_business_logging must stay silent rather than propagate.
    logconfig.ensure_business_logging("fetch")


def test_get_logger_falls_back_to_stdlib():
    """``get_logger`` must always return a usable stdlib logger."""
    log = logconfig.get_logger("darwin_fetcher.does_not_exist")
    assert isinstance(log, logging.Logger)
    assert log.name == "darwin_fetcher.does_not_exist"


# ------------------------------------------------------------------ formatting


def test_file_sink_survives_the_default_format(tmp_path, monkeypatch):
    """The file sink must cope with the library's own default format.

    darwin-logger's default text format carries the console-only
    ``%(log_color)s`` / ``%(reset)s`` placeholders. A file sink built with a
    plain ``logging.Formatter`` raises ``KeyError: 'log_color'`` on the first
    record and the file stays empty, so the persisted file must be checked
    for content rather than for a pinned format string.
    """
    shared = tmp_path / "logs" / "fetch.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    monkeypatch.setenv("DFX_LOG_LEVEL", "INFO")
    logconfig.configure_business_logging(component="fetch")

    logging.getLogger("darwin_fetcher.fetcher").info("hello file")
    line = shared.read_text(encoding="utf-8").strip()

    assert "hello file" in line
    assert "INFO" in line
    assert "Logging error" not in line


def test_file_record_is_plain_text(tmp_path, monkeypatch):
    """End-to-end: the persisted line is plain text, free of ANSI escapes."""
    shared = tmp_path / "logs" / "fetch.log"
    monkeypatch.setenv("DFX_LOG_FILE", str(shared))
    monkeypatch.setenv("DFX_LOG_LEVEL", "INFO")
    logconfig.configure_business_logging(component="fetch")

    logging.getLogger("darwin_fetcher.fetcher").info("hello file")
    line = shared.read_text(encoding="utf-8").strip()

    assert "[INFO] darwin_fetcher.fetcher: hello file" in line
    assert "\x1b[" not in line  # no ANSI escapes in a captured file


# ------------------------------------------------------------------ ai: context


def test_context_fields_are_appended_to_console_lines(tmp_path, monkeypatch, capsys):
    """bind_context carries extra fields onto the console line."""
    from darwin_logger import bind_context, clear_context

    monkeypatch.setenv("DFX_LOG_FILE", "")
    logconfig.configure_business_logging(component="fetch")

    token = bind_context(unit="baostock/stock_daily@2026-11-27")
    try:
        logging.getLogger("darwin_fetcher.fetcher").error("FAIL fetch: boom")
    finally:
        clear_context(token)

    assert "unit=baostock/stock_daily@2026-11-27" in capsys.readouterr().err
