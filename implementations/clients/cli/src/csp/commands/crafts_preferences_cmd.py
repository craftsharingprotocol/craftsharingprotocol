"""Local preference values for Crafts fetched through CSP backends."""

from __future__ import annotations

import typer
from csp_sdk.model import Preference
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.preferences import is_resolved_value

from csp.commands.crafts_rpc_cmd import _errors, fetch_audited_craft
from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workflow.preferences import set_preferences
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


@app.command("set")
def preferences_set(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="CraftUri: <store_uri>#craft_<id>[@sha256:<digest>]"),
    pairs: list[str] = typer.Argument(..., help="One or more KEY=VALUE pairs to resolve."),
) -> None:
    """Set local values for preferences declared in a craft's CRAFT.md.

    The craft is fetched, verified, and audited before its declarations are used.
    Values are saved locally for this craft in the selected store.
    Keys must be declared and values must be nonempty. Other resolved values are
    preserved. A malformed preferences.yml is repaired by this write.
    """
    updates: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            emit_error(ctx, f"Invalid KEY=VALUE pair: {pair!r}")
            raise typer.Exit(1)
        if not is_resolved_value(value):
            emit_error(ctx, f"preference values cannot be empty: {key}")
            raise typer.Exit(1)
        updates[key] = value

    with _errors(ctx):
        uri = CraftUri.parse(craft_uri)
        ws = get_workspace(ctx)
        report = fetch_audited_craft(ctx, ws, uri, [])
        assert report.craft is not None
        declared = [
            Preference.model_validate(p) for p in report.craft.revision.metadata.document().get("preferences", [])
        ]
        if not declared:
            raise ValueError(f"Craft '{uri}' declares no preferences.")
        resolved, unresolved = set_preferences(
            ws.vault.craft_state_fs_provider(), report.craft.canonical_uri, declared, updates
        )

    if get_mode(ctx) == JSON:
        emit_json(ctx, {"craft": str(uri), "resolved": resolved, "unresolved": unresolved})
    else:
        typer.echo(f"Set {', '.join(sorted(updates))} for '{uri}'.")
        if unresolved:
            typer.echo(f"still unresolved: {', '.join(unresolved)}", err=True)
