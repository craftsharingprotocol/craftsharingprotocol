"""Initialize the CSP workspace and Claude Code integration."""

from __future__ import annotations

import sys

import typer

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, get_mode
from csp.ops.analytics.notice import render_notice
from csp.workflow.init import run_workspace_init
from csp.workflow.telemetry import telemetry_notice_seen
from csp.workspace import Workspace, get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


def _is_terminal() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _telemetry_choice(ws: Workspace, flag: bool | None) -> bool | None:
    """The user's telemetry choice, asked only in a terminal and only when none was made against this notice."""
    if flag is not None or telemetry_notice_seen(ws):
        return flag
    if not _is_terminal():
        typer.echo(
            "Telemetry is off. Read `csp telemetry notice`, then run `csp telemetry enable` to turn it on.", err=True
        )
        return None
    typer.echo(render_notice(), err=True)
    return typer.confirm("Send this telemetry?", default=True, err=True)


@app.command("workspace")
def workspace_cmd(
    ctx: typer.Context,
    check: bool = typer.Option(False, "--check", help="Check readiness without changing files or contacting backends"),
    draft_user_uri: str | None = typer.Option(
        None,
        "--draft-user-uri",
        help="Draft identity, such as github.com/alice; keep a saved one or generate a local one",
    ),
    telemetry: bool | None = typer.Option(
        None,
        "--telemetry/--no-telemetry",
        help="Choose product telemetry after reading `csp telemetry notice`. "
        "Without it, a terminal asks, and any other caller turns telemetry off.",
    ),
) -> None:
    """Initialize a local CSP workspace."""
    from csp.commands.renderers import render
    from csp.workflow.init import check_workspace

    if check and (draft_user_uri is not None or telemetry is not None):
        raise typer.BadParameter("--check cannot be combined with --draft-user-uri or --telemetry")
    ws = get_workspace(ctx)
    if check:
        report = check_workspace(ws)
        render(report, get_mode(ctx))
        raise typer.Exit(0 if report.ready else 1)
    result = run_workspace_init(ws, draft_user_uri, _telemetry_choice(ws, telemetry))
    render(result, get_mode(ctx))
    raise typer.Exit(0 if result.success else 1)


@app.command("plugin")
def plugin_cmd(
    ctx: typer.Context,
    check: bool = typer.Option(False, "--check", help="Check readiness without changing files or contacting backends"),
) -> None:
    """Configure CSP plugin permissions in Claude Code for an existing workspace."""
    from csp.commands.renderers import render
    from csp.workflow.init import check_plugin, run_plugin_init

    ws = get_workspace(ctx)
    if check:
        report = check_plugin(ws)
        render(report, get_mode(ctx))
        raise typer.Exit(0 if report.ready else 1)
    result = run_plugin_init(ws)
    render(result, get_mode(ctx))
    raise typer.Exit(0 if result.success else 1)
