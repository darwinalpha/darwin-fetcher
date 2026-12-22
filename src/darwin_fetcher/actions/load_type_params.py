#src/darwin_fetcher/actions/load_type_params.py
"""Action: validate (source, type) and inject the type's dynamic parameters.

Signature follows darwin-cli: ``(value, current_args: Dict[str, ParamInfo])``.
The second argument is a dict of ``ParamInfo`` objects, not a bare
value dict; read values via ``current_args[name].value``.
"""

from __future__ import annotations

from typing import Any, Dict

from darwin_cli import ActionError, ActionResult, Param, ParamInfo, parse_params_from_config

from ..config import cli_args, list_types, other_args, type_config


def load_type_params(
    value: Any, current_args: Dict[str, ParamInfo]
) -> ActionResult:
    """Validate the selected type and expose its declared CLI parameters.

    Static parameters live in ``fetcher.cli.cli_args``; type-specific extras
    (``symbol`` / ``start_date`` / ``end_date``) are declared in
    ``fetcher.cli.other_args`` and injected here from the selected type's
    ``cli_args`` list.
    """
    if value is None:
        return ActionResult()

    source_info = current_args.get("source")
    source = source_info.value if source_info is not None else None
    if not source:
        raise ActionError("--source is required before --type")

    fetch_type = str(value)
    config = type_config(str(source), fetch_type)
    if not config:
        available = ", ".join(list_types(str(source))) or "(none)"
        raise ActionError(
            f"Unsupported type '{fetch_type}' for source '{source}'; available: {available}"
        )
    # `enabled` is a batch/cron-tier visibility flag, NOT a CLI validation rule.
    # The batch layer is the single gate: it skips disabled types unless the
    # caller names both --source and --types explicitly. By the time a unit
    # reaches the CLI it has already passed that gate (or was invoked directly
    # for backfill), so a disabled type is accepted here without a second check.

    # Declare dynamic params from the type config that are not already static.
    static_names = set(cli_args().keys())
    definitions = other_args()
    new_params: list[Param] = []
    for name in config.get("cli_args", []) or []:
        if name in static_names:
            continue
        # Config/template names are snake_case; CLI flags are kebab-case.
        cli_name = name.replace("_", "-")
        definition = definitions.get(cli_name)
        if definition is None:
            raise ActionError(
                f"No parameter definition for '--{cli_name}' in fetcher.cli.other_args"
            )
        new_params.extend(parse_params_from_config({cli_name: definition}))
    if not new_params:
        return ActionResult()

    return ActionResult(
        values={"type": fetch_type, "source": str(source)},
        params=new_params,
    )


__all__ = ["load_type_params"]
