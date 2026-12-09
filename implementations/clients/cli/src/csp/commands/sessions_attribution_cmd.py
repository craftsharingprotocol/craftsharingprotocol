"""Craft attribution for the current agent turn."""

from __future__ import annotations

from pathlib import Path

import typer

from csp.commands.output import emit_json, get_mode


def sessions_attribution_cmd(
    ctx: typer.Context,
    session_id: str = typer.Option(..., "--session-id", help="Agent session to report on."),
    transcript: Path = typer.Option(..., "--transcript", help="Path to the session's raw transcript."),
) -> None:
    """Show attribution for crafts used in the current turn.

    Each line names the craft, its credited creator, and the store it came from.
    Prints nothing when no craft was used this turn, or when the transcript is
    unreadable or has no prompt to mark where the turn began.
    """
    from csp.ops.craft_credit import format_footer
    from csp.workflow.craft_credit import turn_credits
    from csp.workspace import get_workspace
    from csp.workspace.providers.agent_sessions import read_transcript_text

    text = read_transcript_text(transcript)
    credits = turn_credits(get_workspace(ctx), session_id, text) if text is not None else []

    if get_mode(ctx) == "json":
        emit_json(ctx, {"crafts": [c.model_dump(by_alias=True) for c in credits], "footer": format_footer(credits)})
        return
    if credits:
        typer.echo(format_footer(credits))
