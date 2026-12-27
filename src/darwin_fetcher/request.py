#src/darwin_fetcher/request.py
"""Build a darwin-collector CollectRequest from rendered config + CLI args."""

from __future__ import annotations

import os
import re
from datetime import date, timedelta
from typing import Any, Dict

from darwin_calendar import (
    DATES_LIST,
    compact_date,
    date_to_millis_end,
    date_to_millis_start,
    normalize_date,
)
from .constants import DATEX_ENV
from .dates import last_trading_day, run_date_params
from .errors import ConfigError

_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")

# All date-like parameters preprocessed by the fetch pipeline, matching the
# reference implementation's DATES_LIST: date / year / month / start_date /
# end_date. ``year`` and ``month`` may stay non-ISO (e.g. "2026", "2026-11"),
# so normalization is best-effort per key.
DATES_KEYS: tuple[str, ...] = tuple(DATES_LIST)


def ensure_default_date_in_params(
    params: Dict[str, Any],
    *,
    cli_args: Any = None,
    exchange: str | None = None,
    download_date: str | None = None,
) -> Dict[str, Any]:
    """Fill ``date`` with the last trading day when the caller omitted ``--date``.

    The default only applies to types that *declare* ``date`` in their
    ``cli_args`` -- the reference implementation (old-fetch) attaches the
    default-date action to the ``date`` argument, so a type that never
    declares ``--date`` must not grow one implicitly. Types without ``date``
    are snapshot/meta types; they key their paths by ``{datex_c}`` (the run
    day) instead.

    ``exchange`` selects the trading calendar: the last *available* trading
    day differs per market, because the CN and US sessions of the same
    calendar day become ready at different times.
    """
    result = dict(params)
    if result.get("date"):
        return result
    declared = list(cli_args or [])
    if "date" not in declared:
        return result
    result["date"] = download_date or last_trading_day(exchange=exchange)
    return result


def ensure_datex_in_params(
    params: Dict[str, Any],
    *,
    exchange: str | None = None,
    run_date: str | None = None,
) -> Dict[str, Any]:
    """Add the run-day placeholders (``datex`` family) to the template context.

    ``datex``/``datex_c``/``datex_ms``/``datex_ms_end`` describe *when the
    script ran* in the exchange's timezone and are independent of the CLI
    ``--date`` argument. ``run_date`` pins the day explicitly; otherwise the
    day is taken from the ``DFX_DATEX`` environment variable (set by the shell
    wrapper so the resolving and fetching processes agree) and finally from
    the wall clock.
    """
    result = dict(params)
    day = run_date or os.environ.get(DATEX_ENV) or None
    if day:
        try:
            compact_date(day)
        except (TypeError, ValueError):
            # An unusable override must not break the run: fall back to the
            # wall clock rather than failing the whole unit.
            day = None
    result.update(run_date_params(exchange, day=day))
    return result


def canonicalize_param_keys(params: Dict[str, Any]) -> Dict[str, Any]:
    """Map CLI kebab-case keys to the snake_case names used by templates/SDK."""
    return {key.replace("-", "_"): value for key, value in params.items()}


def normalize_dates_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize every date-like value in DATES_LIST to ISO form where possible.

    ``date`` / ``start_date`` / ``end_date`` must be full dates and are
    normalized to YYYY-MM-DD. ``year`` / ``month`` values that cannot be parsed
    as a full date are left untouched (e.g. "2026", "2026-11").
    """
    result = dict(params)
    for key in DATES_KEYS:
        value = result.get(key)
        if isinstance(value, str) and value:
            try:
                result[key] = normalize_date(value)
            except ValueError:
                # Partial dates such as year="2026" or month="2026-11" are
                # legitimate path variables; keep them verbatim.
                pass
    return result


def expand_date_range_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Populate start_date/end_date from ``date`` when they are absent.

    Mirrors the reference CLI's ``expand_date_to_range`` Action: a single-date
    type still carries an end_date, which is what the mindate gate compares.
    Explicit start_date/end_date values always win.
    """
    result = dict(params)
    date = result.get("date")
    if isinstance(date, str) and date:
        if result.get("start_date") is None:
            result["start_date"] = date
        if result.get("end_date") is None:
            result["end_date"] = date
    return result


def ensure_year_month_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Derive year / month / day from date, falling back to start_date."""
    result = dict(params)
    source = result.get("date") or result.get("start_date")
    if isinstance(source, str):
        parts = source.split("-")
        if len(parts) == 3:
            result.setdefault("year", parts[0])
            result.setdefault("month", f"{parts[0]}-{parts[1]}")
            result.setdefault("day", parts[2])
    return result


def compact_dates_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Add compact ``YYYYMMDD`` variants for every DATES_LIST key present.

    ``date_c`` serves daily/meta/single, ``start_date_c`` / ``end_date_c``
    serve hist, and ``year_c`` / ``month_c`` remain available for path templates.
    Partial values (year="2026") are compacted verbatim.
    """
    result = dict(params)
    for key in DATES_KEYS:
        value = result.get(key)
        if isinstance(value, str) and value:
            compact = value.replace("-", "")
            result.setdefault(f"{key}_c", compact)
    return result


def ensure_exclusive_end_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Derive ``end_date_next`` (end_date + 1 day) for APIs with exclusive end.

    Some providers (notably yfinance) treat the ``end`` bound as exclusive: a
    single-date request ``start=end=D`` returns no rows. Templates that need an
    inclusive last day can use ``{end_date_next}`` while path templates keep
    using the original compact ``end_date_c``.
    """
    result = dict(params)
    end_date = result.get("end_date")
    if isinstance(end_date, str):
        try:
            year, month, day = (int(part) for part in end_date.split("-"))
            result["end_date_next"] = (date(year, month, day) + timedelta(days=1)).isoformat()
        except (ValueError, TypeError):
            pass
    return result


def ensure_millis_in_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Add UTC+8 millisecond bounds for range types.

    ``start_date_ms`` is 00:00:00.000 and ``end_date_ms`` is 23:59:59.999
    (UTC+8) of the respective day. APIs that take epoch-millisecond windows
    (tickflow's ``klines.get``) consume them via ``{start_date_ms}`` /
    ``{end_date_ms}`` template placeholders.
    """
    result = dict(params)
    start = result.get("start_date")
    if isinstance(start, str) and start:
        try:
            result["start_date_ms"] = date_to_millis_start(start)
        except (ValueError, TypeError):
            pass
    end = result.get("end_date")
    if isinstance(end, str) and end:
        try:
            result["end_date_ms"] = date_to_millis_end(end)
        except (ValueError, TypeError):
            pass
    return result


def render_template(value: Any, context: Dict[str, Any]) -> Any:
    """Render ``{name}`` placeholders recursively; raise on unresolved ones."""
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in context:
                raise ConfigError(f"Unresolved template placeholder: {{{key}}}")
            return str(context[key])

        rendered = _PLACEHOLDER.sub(replace, value)
        if _PLACEHOLDER.search(rendered):
            raise ConfigError(f"Unrendered template value: {value}")
        return rendered
    if isinstance(value, dict):
        return {k: render_template(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, context) for v in value]
    return value


def normalize_params(
    cli_args: Dict[str, Any],
    *,
    type_config: Dict[str, Any],
    source: str | None = None,
    fetch_type: str | None = None,
) -> Dict[str, Any]:
    """Normalize CLI args into the full template context for one type.

    The **single place** parameters are processed: canonicalize the CLI keys,
    then run the whole ``ensure*`` / ``normalize*`` / ``expand*`` chain so
    every derived placeholder (``date_c``, ``year``, ``datex``, ``end_date_next``,
    ``start_date_ms`` ...) is present up front. Config templates may reference
    any of them -- path templates use ``{source}`` / ``{type}``, SDK kwargs
    use the millisecond/exclusive-end keys -- so none is deferred to the
    point of use: an absent key would otherwise surface only later as an
    ``Unresolved template placeholder`` error. Both callers (path resolution
    and request construction) share this one chain, so the two contexts can
    never drift.

    ``source`` / ``fetch_type``, when given, are injected as ``{source}`` /
    ``{type}`` and override any CLI-provided values.
    """
    params: Dict[str, Any] = {
        key: value
        for key, value in canonicalize_param_keys(cli_args).items()
        if value is not None and key not in ("source", "type", "root")
    }
    if source is not None:
        params["source"] = source
    if fetch_type is not None:
        params["type"] = fetch_type
    exchange = type_config.get("exchange")
    params = ensure_default_date_in_params(
        params,
        cli_args=type_config.get("cli_args") or [],
        exchange=exchange,
    )
    params = normalize_dates_in_params(params)
    params = expand_date_range_in_params(params)
    params = ensure_year_month_in_params(params)
    params = compact_dates_in_params(params)
    params = ensure_datex_in_params(params, exchange=exchange)
    params = ensure_exclusive_end_in_params(params)
    params = ensure_millis_in_params(params)
    return params


def build_request(
    *,
    source: str,
    type_config: Dict[str, Any],
    cli_args: Dict[str, Any],
    fetch_type: str | None = None,
    rate_limit: Dict[str, Any] | None = None,
    credentials: Dict[str, Any] | None = None,
) -> "CollectRequest":
    """Construct a CollectRequest for one collection task.

    Normalization goes through :func:`normalize_params`, the single
    parameter-processing entry point shared with path resolution; the rendered
    SDK kwargs see the same context the path templates do.

    ``darwin-collector`` is imported here rather than at module scope: it pulls
    pandas, and this module is also the path-resolution entry point, which must
    stay free of it (one process per fetch unit).
    """
    from darwin_collector import CollectRequest, Policies
    from darwin_collector.policies import RateLimitPolicy, RetryPolicy

    params = normalize_params(
        cli_args,
        type_config=type_config,
        source=source,
        fetch_type=fetch_type,
    )

    kwargs = render_template(type_config.get("kwargs", {}), params)
    # Throttling/retry: the caller (fetcher.run_fetch) already resolved the
    # per-key fallback chain (type -> source -> common -> default); a partial
    # dict here just means "use the library defaults for what is missing".
    # Retrying belongs in this tier, not in the shell: the policy can see the
    # exception type, back off, and re-authenticate once -- re-running the whole
    # unit from bash would multiply attempts and pay a fresh login each time.
    # run_fetch passes the already-resolved four-level rate_limit chain; do not
    # let a type-level block shadow it (that would drop source-level knobs).
    rate_limit = rate_limit or type_config.get("rate_limit") or {}
    page_interval = float(rate_limit.get("page_interval") or 0)
    max_retries = int(rate_limit.get("max_retries") or 3)
    retry_interval = float(rate_limit.get("retry_interval") or 0.5)
    retry_backoff = float(rate_limit.get("retry_backoff") or 2.0)
    # Two distinct pacing layers, never stacked:
    #   - unit-to-unit gap = config rate_limit.interval (or CLI --sleep),
    #     applied once per unit by fetcher.run_fetch;
    #   - within-unit pagination gap = config rate_limit.page_interval, mapped
    #     to RateLimitPolicy.interval_ms here (default 0 = no extra sleep).
    # The reactive on_rate_limit() cooldown stays enabled independently.
    policies = Policies(
        rate_limit=RateLimitPolicy(interval_ms=int(round(page_interval * 1000))),
        retry=RetryPolicy(
            # max_retries means retries AFTER the first call (see config.py),
            # while RetryPolicy counts total attempts -- hence +1.
            max_attempts=max_retries + 1,
            base_delay_ms=int(retry_interval * 1000),
            backoff=retry_backoff,
        ),
    )

    return CollectRequest(
        source=source,
        method=str(type_config.get("method") or type_config.get("api") or ""),
        params=kwargs,
        credentials=credentials,
        policies=policies,
        fake=bool(cli_args.get("dry-run", False)),
    )


__all__ = [
    "DATES_KEYS",
    "ensure_default_date_in_params",
    "ensure_datex_in_params",
    "canonicalize_param_keys",
    "normalize_dates_in_params",
    "expand_date_range_in_params",
    "ensure_year_month_in_params",
    "compact_dates_in_params",
    "ensure_exclusive_end_in_params",
    "ensure_millis_in_params",
    "normalize_params",
    "render_template",
    "build_request",
]
