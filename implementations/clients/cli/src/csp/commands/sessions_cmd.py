"""csp sessions -- session management commands."""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import NoReturn

import typer

from csp.commands._lazy import lazy_command, lazy_group
from csp.commands.output import JSON, RICH_MARKUP, emit_error, emit_json, get_mode
from csp.ops.sessions import DEFAULT_SESSION_SEARCH_LIMIT
from csp.workflow.sessions import (
    HostSessionReview,
    list_sessions,
    mark_mined,
    search_transcripts,
    show_session,
)
from csp.workspace import get_workspace

app = typer.Typer(
    cls=lazy_group(
        {},
        commands={
            "attribution": lazy_command(
                "csp.commands.sessions_attribution_cmd", "sessions_attribution_cmd", name="attribution"
            ),
        },
        help_order=("list", "search", "show", "mark-processed", "attribution"),
    ),
    rich_markup_mode=RICH_MARKUP,
    no_args_is_help=True,
)


def _summary(review: HostSessionReview) -> dict:
    return {
        "host": review.host,
        "session": review.session,
        "revision": review.revision,
        "last_activity": review.last_activity,
        "working_directory": review.working_directory,
        "processed": review.processed,
        "hint_count": len(review.hints),
    }


def _session_error(exc: OSError | ValueError) -> NoReturn:
    emit_error(None, exc)
    raise typer.Exit(1) from exc


@app.command("list")
def sessions_list(
    ctx: typer.Context,
    unprocessed: bool = typer.Option(
        False, "--unprocessed", help="Only completed sessions whose current content has not been mined"
    ),
    has_hints: bool = typer.Option(False, "--has-hints", help="Only sessions with parsed assistant craft hints"),
    limit: int = typer.Option(20, "--limit", min=1, max=1000, help="Maximum sessions, newest activity first"),
) -> None:
    """List the sessions your agent hosts keep, with content revisions and mining state.

    A session is completed once its transcript has not changed for 15 minutes.
    """
    try:
        reviews = list_sessions(get_workspace(ctx), unprocessed=unprocessed, has_hints=has_hints, limit=limit + 1)
    except (OSError, ValueError) as exc:
        _session_error(exc)
    truncated = len(reviews) > limit
    reviews = reviews[:limit]
    if get_mode(ctx) == JSON:
        emit_json(ctx, {"sessions": [_summary(review) for review in reviews], "truncated": truncated})
    else:
        for review in reviews:
            typer.echo(
                f"{review.host}  {review.session}  {review.last_activity}  hints={len(review.hints)}  "
                f"{'processed' if review.processed else 'unprocessed'}  {review.working_directory}\n  {review.revision}"
            )

        if truncated:
            typer.echo("More sessions available; increase --limit or filter the list.")


@app.command("show")
def sessions_show(
    ctx: typer.Context,
    session: str = typer.Argument(..., help="Full session ID or unambiguous substring"),
    hints: bool = typer.Option(False, "--hints", help="Show parsed craft hints instead of the conversation"),
) -> None:
    """Read a session or its hints without reconstructing transcript paths."""
    try:
        review = show_session(get_workspace(ctx), session)
    except (OSError, ValueError) as exc:
        _session_error(exc)
    if get_mode(ctx) == JSON:
        emit_json(
            ctx,
            _summary(review)
            | {
                "hints" if hints else "messages": [hint._asdict() for hint in review.hints]
                if hints
                else [asdict(message) for message in review.messages]
            },
        )
    else:
        typer.echo(f"{review.host}  {review.session}\n{review.revision}")
        if hints:
            for hint in review.hints:
                typer.echo(f"\n{hint.description}")
        else:
            for message in review.messages:
                typer.echo(f"\n{message.role} {message.timestamp}\n{message.text}")


@app.command("mark-processed")
def sessions_mark_processed(
    ctx: typer.Context,
    session: str = typer.Argument(..., help="Session reviewed for craft extraction"),
    revision: str = typer.Option(..., "--revision", help="Revision returned by list or show for the content reviewed"),
) -> None:
    """Finish reviewing all session candidates, including intentionally saving none.

    Changed content requires another review. Saving one craft does not finish a session.
    """
    try:
        review = mark_mined(get_workspace(ctx), session, revision)
    except (OSError, ValueError) as exc:
        _session_error(exc)
    emit_json(ctx, _summary(review) | {"processed": True})


@app.command("search")
def sessions_search(
    ctx: typer.Context,
    pattern: str = typer.Argument(..., help="Case-insensitive regular expression"),
    files_only: bool = typer.Option(False, "--files-only", help="Print matching transcript paths without excerpts"),
    unprocessed: bool = typer.Option(
        False, "--unprocessed", help="Search only completed sessions whose current content has not been mined"
    ),
    limit: int = typer.Option(
        DEFAULT_SESSION_SEARCH_LIMIT, "--limit", min=1, help="Maximum matching sessions to return, newest first"
    ),
) -> None:
    """Search readable text in the session transcripts your agent hosts keep, including tool results.

    Transcripts are read where the host keeps them. Nothing is copied.
    Five snippets per session are shown, with counts for further matching lines.
    Line numbers refer to JSONL conversation records in the returned path (a Devin
    export is converted first). A result_limit notice appears when another
    matching session is omitted.
    """
    from csp.commands.renderers import render

    try:
        report = search_transcripts(
            get_workspace(ctx), pattern, unprocessed=unprocessed, limit=limit, files_only=files_only
        )
    except (re.error, ValueError) as exc:
        raise typer.BadParameter(str(exc), param_hint="PATTERN") from exc
    except OSError as exc:
        emit_error(ctx, f"Could not search sessions: {exc}")
        raise typer.Exit(1) from exc
    render(report, get_mode(ctx))
    raise typer.Exit(0 if report.files else 1)
