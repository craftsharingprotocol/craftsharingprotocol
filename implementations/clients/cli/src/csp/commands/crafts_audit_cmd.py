"""Run and record isolated craft audits."""

from __future__ import annotations

from pathlib import Path

import typer
from csp_sdk.model.errors import CspError as ModelError
from csp_sdk.model.identity import CraftUri

from csp.commands.output import JSON, MODE, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workflow.audit import audit_craft, audit_remote_craft
from csp.workspace import get_workspace


def crafts_audit_cmd(
    ctx: typer.Context,
    craft: str = typer.Argument(
        ..., help="Local craft folder or CRAFT.md, or CraftUri to fetch through its registered CSP backend."
    ),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Audit a local craft folder or a complete revision fetched through its CSP backend.

    Local folders may contain CRAFT.md drafts without a manifest. CraftUris
    fetch and verify every revision file before the auditors in auditors.yml run.
    Runs every registered auditor and records the result locally for the exact content.
    A working copy from `csp craft clean` is audited for the stores it was prepared for,
    and the verdict clears publication only to those stores.
    """
    apply_global_overrides(ctx, output, debug)
    try:
        target = CraftUri.parse(craft) if "://" in craft or craft.lower().startswith("csp+") else Path(craft)
        ws = get_workspace(ctx)
        result = audit_remote_craft(target, ws) if isinstance(target, CraftUri) else audit_craft(target, ws)
    except (ModelError, ValueError, RuntimeError, OSError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc

    if get_mode(ctx) == JSON:
        emit_json(ctx, result)
    else:
        typer.echo(f"audit recorded: cleared={str(result.cleared).lower()} revision={result.revision}")
        if result.destinations:
            typer.echo(f"audited for: {', '.join(result.destinations)}")
        elif isinstance(target, Path):
            typer.echo("audited for no destination: clean the craft for a store before publishing it there")
    if not result.cleared:
        raise typer.Exit(1)
