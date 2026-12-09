"""Inspect SDK document JSON Schemas."""

from __future__ import annotations

import json
from typing import Optional

import typer
from csp_sdk.model.schemas import document_schema, schema_names

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, emit_error

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def schema_main(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Inspect SDK document JSON Schemas.

    Use craft_metadata for CRAFT.md frontmatter and store_metadata for csp_store.json.
    Output is JSON. Schemas describe field structure; SDK parsing also checks
    semantic constraints.
    """
    apply_global_overrides(ctx, output, debug)


@app.command("list")
def schema_list() -> None:
    """List available SDK document schema names as JSON."""
    typer.echo(json.dumps(schema_names(), indent=2))


@app.command("get")
def schema_get(
    name: Optional[str] = typer.Argument(None, help="SDK document schema name"),
    all_schemas: bool = typer.Option(False, "--all-schemas", help="Dump all SDK document JSON Schemas keyed by name"),
) -> None:
    """Dump one SDK document JSON Schema, or all with --all-schemas."""
    if name is not None and all_schemas:
        raise typer.BadParameter("Provide either NAME or --all-schemas.")

    if all_schemas:
        typer.echo(json.dumps({name: document_schema(name) for name in schema_names()}, indent=2))
        return

    if name is None:
        raise typer.BadParameter("Provide either NAME or --all-schemas.")

    try:
        result = document_schema(name)
    except KeyError:
        emit_error(None, f'"{name}" is not a recognised schema name')
        raise typer.Exit(1) from None

    typer.echo(json.dumps(result, indent=2))
