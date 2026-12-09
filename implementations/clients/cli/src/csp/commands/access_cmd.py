"""csp status access -- report what CSP can and cannot do in this environment."""

from __future__ import annotations

import typer

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, get_mode
from csp.commands.renderers import render
from csp.workflow.status import collect_access
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP)


@app.callback(invoke_without_command=True)
def access_cmd(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Check that CSP can write its workspace, reach backends and start an agent.

    Each check reports a failure class when it is unavailable: network,
    permission, read_only_fs, process_start, or other for a failure that is not an
    environment limit. The exit status is nonzero when any check is
    unavailable.
    """
    apply_global_overrides(ctx, output, debug)
    ws = get_workspace(ctx)
    report = collect_access(ws)
    render(report, get_mode(ctx))
    raise typer.Exit(0 if report.ok else 1)
