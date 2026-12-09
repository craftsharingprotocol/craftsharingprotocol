"""CSP usage metrics: local totals and the most used crafts."""

from __future__ import annotations

import typer

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, get_mode
from csp.commands.renderers import render
from csp.workspace import get_workspace

DEFAULT_LIMIT = 10

app = typer.Typer(rich_markup_mode=RICH_MARKUP)


@app.callback(invoke_without_command=True)
def usage_cmd(
    ctx: typer.Context,
    limit: int = typer.Option(
        DEFAULT_LIMIT, "--limit", min=1, help="Most used crafts to list. Totals always cover every craft."
    ),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Show local craft usage: totals and the crafts you use most.

    Totals cover every craft load in the local csp.craft.loaded.jsonl: loads,
    distinct crafts, distinct known sessions, and the last load time.
    Crafts are ranked by loads, grouping revisions and locations by stable craft
    ID and showing the latest pinned craft_uri.
    Reads local events regardless of the telemetry setting and contacts no network.
    """
    apply_global_overrides(ctx, output, debug)
    ws = get_workspace(ctx)
    render(ws.usage.report(limit), get_mode(ctx))
