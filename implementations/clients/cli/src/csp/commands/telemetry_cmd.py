"""Product telemetry controls and delivery integration."""

from __future__ import annotations

import typer

from csp.commands.output import JSON, RICH_MARKUP, emit_error, emit_json, get_mode
from csp.commands.renderers import _plural
from csp.workflow.config import set_telemetry_enabled
from csp.workflow.telemetry import send_telemetry, telemetry_status
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


def _show_status(ctx: typer.Context) -> None:
    status = telemetry_status(get_workspace(ctx))
    if get_mode(ctx) == JSON:
        emit_json(ctx, status.model_dump(by_alias=True))
        return
    typer.echo(f"Product telemetry: {'enabled' if status.enabled else 'disabled'}")
    typer.echo(f"Setting source: {status.setting_source}")
    typer.echo(f"Notice: {'reviewed' if status.notice_current else 'not reviewed. Read `csp telemetry notice`'}")
    typer.echo("Local craft history: retained")
    typer.echo(f"Pending telemetry: {status.pending_events} events")


@app.command("status")
def status_cmd(ctx: typer.Context) -> None:
    """Show the effective telemetry setting, its source, and pending event count."""
    _show_status(ctx)


@app.command("notice")
def notice_cmd(ctx: typer.Context) -> None:
    """Show what product telemetry sends and what it never sends.

    The text is generated from the code that builds each batch.
    """
    from csp.ops.analytics.notice import NOTICE_VERSION, render_notice

    text = render_notice()
    if get_mode(ctx) == JSON:
        emit_json(ctx, {"version": NOTICE_VERSION, "text": text})
        return
    typer.echo(text)


@app.command("enable")
def enable_cmd(ctx: typer.Context) -> None:
    """Enable product telemetry for new events, subject to CSP_TELEMETRY.

    Local history is never backfilled into the delivery queue.
    """
    from csp.ops.analytics.notice import render_notice

    if get_mode(ctx) != JSON:
        typer.echo(render_notice())
        typer.echo()
    set_telemetry_enabled(get_workspace(ctx), enabled=True, acknowledge=True)
    _show_status(ctx)


@app.command("disable")
def disable_cmd(ctx: typer.Context) -> None:
    """Disable product telemetry and discard pending delivery entries.

    Local craft history is retained. CSP_TELEMETRY overrides the saved setting.
    """
    set_telemetry_enabled(get_workspace(ctx), enabled=False, acknowledge=True)
    _show_status(ctx)


@app.command("preview")
def preview_cmd(ctx: typer.Context) -> None:
    """Show the exact completed-day PostHog batch without sending or draining it.

    Today's events stay queued until the UTC day ends. Disabled telemetry
    produces no batch, even when local history exists.
    """
    report = send_telemetry(get_workspace(ctx), dry_run=True)
    emit_json(ctx, report.model_dump(by_alias=True, exclude_none=True))
    if report.error:
        raise typer.Exit(1)


@app.command("send", hidden=True)
def send_telemetry_cmd(
    ctx: typer.Context,
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would be sent; send and drain nothing."),
    background: bool = typer.Option(False, "--background", help="Start a delivery worker and return immediately."),
) -> None:
    """Send the next completed-day usage and error batch and acknowledge it.

    Today's events are held until the day ends. Failed delivery leaves pending
    events queued for retry. --background starts a worker without waiting for
    the network. A run with nothing pending is success.
    """
    ws = get_workspace(ctx)
    if background:
        if dry_run:
            raise typer.BadParameter("--background cannot combine with --dry-run")
        from csp.telemetry_sender import start_telemetry_sender

        start_telemetry_sender(ws.root)
        return
    report = send_telemetry(ws, dry_run=dry_run)

    mode = get_mode(ctx)
    if mode == JSON:
        emit_json(ctx, report.model_dump(by_alias=True, exclude_none=True))
        if report.error:
            raise typer.Exit(1)
        return

    if report.error:
        emit_error(ctx, f"telemetry delivery failed; pending events retained: {report.error}")
        raise typer.Exit(1)
    if not report.telemetry_enabled:
        typer.echo("Telemetry is disabled. Nothing sent.")
        return
    prefix = "[dry-run] " if report.dry_run else ""
    if not report.events_sent:
        typer.echo(f"{prefix}No telemetry pending.")
        return
    verb = "Would send" if report.dry_run else "Sent"
    detail = ", ".join(f"{kind} {count}" for kind, count in sorted(report.by_event_name.items()))
    suffix = f"  |  {detail}" if detail else ""
    typer.echo(f"{prefix}{verb} {report.events_sent} telemetry {_plural('event', report.events_sent)}.{suffix}")
