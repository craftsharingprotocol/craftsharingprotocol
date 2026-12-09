"""csp status -- collect and display CSP system status."""

from __future__ import annotations

import typer

from csp.commands.access_cmd import app as _access_app
from csp.commands.latest_release_cmd import app as _latest_release_app
from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, get_mode
from csp.commands.renderers import render
from csp.workflow.status import collect_status
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP)
app.add_typer(_access_app, name="access")
app.add_typer(_latest_release_app, name="latest-release", help="Check for a newer CSP release than the one installed")


@app.callback(invoke_without_command=True)
def status_cmd(
    ctx: typer.Context,
    with_plugin: bool = typer.Option(False, "--with-plugin", help="Include CSP plugin setup checks"),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Show workspace status, servers, and stores.

    Report the workspace in use.
    Check server startup and protocol compatibility through RPC discovery. Resolve
    every registered store and the draft store through its backend, showing local
    source, trust, and destination settings alongside validity and audience scope.
    Destination membership does not establish write permission. Failed checks
    remain visible alongside successful results and cause a nonzero exit.
    Backend error fields contain SDK error documents in JSON and recovery details
    in terminal output. Local diagnostics use text.
    """
    apply_global_overrides(ctx, output, debug)
    if ctx.invoked_subcommand:
        return

    ws = get_workspace(ctx)
    report = collect_status(ws, plugin=with_plugin)
    mode = get_mode(ctx)
    render(report, mode)
    raise typer.Exit(0 if report.healthy else 1)
