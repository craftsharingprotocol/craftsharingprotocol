"""Run destination-aware cleaning through registered SDK backends."""

from __future__ import annotations

from pathlib import Path

import typer
from csp_sdk.model.errors import CspError as ModelError
from csp_sdk.model.identity import CraftUri

from csp import __version__
from csp.commands.output import MODE, apply_global_overrides, emit_error, emit_json
from csp.workflow.clean import prepare_snapshot
from csp.workspace import get_workspace


def crafts_clean_cmd(
    ctx: typer.Context,
    craft: str | None = typer.Argument(
        None, help="CraftUri of a draft, or of a craft in another store, to stage for selected destinations."
    ),
    store: list[str] = typer.Option(
        ...,
        "--store",
        help="Destination store URI or alias to resolve through its CSP backend (repeatable).",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        help="Folder with your edited copy of a craft, instead of a CraftUri. Requires --base.",
    ),
    base: str | None = typer.Option(
        None,
        "--base",
        help="Pinned CraftUri of the revision --path was copied from. Its digest is the new revision's parent.",
    ),
    context: str = typer.Option(
        "", "--context", help="Sharing context or answers for the cleaner; does not override verified access facts."
    ),
    replace_pending: bool = typer.Option(
        False,
        "--replace-pending",
        help="Replace a copy with a pending publication after reviewing each destination's result.",
    ),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Stage a draft or store craft cleaned for selected destinations.

    Returns the prepared content digest, destination audience scopes, changed files,
    findings and sharing questions. Questions block publication. Answer them with
    --context on another clean, then audit and review the prepared result.

    A draft is published under the destination store's identity, which becomes its
    author. Destinations that resolve to different identities need separate cleans.

    With --path and --base, stages your edited copy of a craft as its next revision.
    Audit the result, then publish it with `csp craft update`. An edited draft is
    staged for the draft store alone, without the clean agent, and needs no audit.
    """
    apply_global_overrides(ctx, output, debug)
    if (craft is None) == (path is None):
        raise typer.BadParameter("give a CraftUri, or --path with --base")
    if (path is None) != (base is None):
        raise typer.BadParameter("--path and --base go together")
    ws = get_workspace(ctx)
    target = craft if base is None else base

    try:
        if "://" not in str(target):
            raise ValueError(f"{target} is not a CraftUri; clean a draft or a store craft by its CraftUri")
        result = prepare_snapshot(
            CraftUri.parse(str(target)),
            store,
            ws,
            context=context,
            revision_path=path,
            replace_pending=replace_pending,
            environment={"csp.client.name": "cli", "csp.client.version": __version__},
        )
    except (ModelError, OSError, ValueError, RuntimeError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1)

    emit_json(ctx, result.model_dump(by_alias=True, exclude_none=True))
