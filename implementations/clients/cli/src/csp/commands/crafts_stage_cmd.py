"""Stage an editable working copy of a published or draft revision."""

from __future__ import annotations

import typer
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import CspError as ModelError
from csp_sdk.model.identity import CraftUri

from csp.commands.output import MODE, apply_global_overrides, emit_error, emit_json
from csp.workflow.audit import AuditRequiredError
from csp.workflow.stage import stage_revision
from csp.workspace import get_workspace


def crafts_stage_cmd(
    ctx: typer.Context,
    craft: str = typer.Argument(..., help="Pinned CraftUri of the published or draft revision to edit."),
    replace: bool = typer.Option(False, "--replace", help="Discard an existing working copy of this craft."),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Stage an editable working copy of a published or draft revision.

    The revision is verified, then copied to a working folder. A published revision is
    audited first. A draft is not audited, and a discarded draft is refused. Its CRAFT.md
    holds only known metadata fields. Returns craft_path, the pinned base, index_digest and
    index. Edit the copy, then run `csp craft clean --path <craft_path> --base <base>`.
    Staging records no content delivery. An existing working copy of the craft is kept,
    and staging stops, unless --replace discards it.
    """
    apply_global_overrides(ctx, output, debug)
    ws = get_workspace(ctx)
    try:
        result = stage_revision(ws, CraftUri.parse(craft), replace=replace)
    except AuditRequiredError as exc:
        emit_error(ctx, f"craft blocked by audit: {exc}", craft=craft)
        raise typer.Exit(1) from exc
    except (ModelError, OperationError, OSError, ValueError, RuntimeError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc

    for warning in result.warnings:
        typer.echo(f"Warning: {warning}", err=True)
    emit_json(ctx, result.model_dump(by_alias=True, mode="json"))
