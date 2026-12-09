"""csp status latest-release -- check for a newer CSP plugin release."""

from __future__ import annotations

import typer

from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_json, get_mode
from csp.workflow.plugin_release import check_latest_release
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP)


@app.callback(invoke_without_command=True)
def latest_release_cmd(
    ctx: typer.Context,
    refresh: bool = typer.Option(False, "--refresh", help="Bypass the 24h cache and check GitHub now."),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Check whether a newer CSP release exists than the one installed."""
    apply_global_overrides(ctx, output, debug)
    ws = get_workspace(ctx)
    status = check_latest_release(ws, refresh=refresh)

    if get_mode(ctx) == JSON:
        emit_json(ctx, status.model_dump(by_alias=True))
        return

    if not status.checked:
        typer.echo(f"not checked ({status.reason})" if status.reason else "not checked")
        return
    if status.update_available:
        typer.echo(f"v{status.installed_version} installed, v{status.latest_version} available")
    else:
        typer.echo(f"v{status.installed_version} (latest)")
