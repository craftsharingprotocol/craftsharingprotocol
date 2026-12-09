"""Integration event recording."""

from __future__ import annotations

import json
import sys

import typer
from csp_sdk.model.errors import CspError
from pydantic import ValidationError

from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.formats.events import EventAttributes
from csp.ops.analytics.definitions import resolve_event_definition
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)

# A hook-supplied payload is bounded before it is parsed, so an oversized or
# runaway payload cannot be turned into an in-memory object first.
MAX_PAYLOAD_BYTES = 8192


@app.command("record", hidden=True)
def record_cmd(
    ctx: typer.Context,
    event_name: str = typer.Argument(..., help="Canonical event name, such as csp.skill.read."),
    payload: str = typer.Option(
        "-", "--payload", help="JSON object of event attributes, or '-' to read it from stdin."
    ),
) -> None:
    """Record one analytics event, from outside the CLI process.

    For callers that cannot import ``csp``, such as Claude Code plugin hooks.
    The event is always stored locally; it is queued for telemetry only if
    telemetry is enabled.

    Attributes are validated against the event definition, which rejects unknown keys
    and out-of-range values. This is a typed ingestion point, not a passthrough.
    Missing agent host and conversation attributes use observed host metadata when
    it matches the supplied agent host. Supplied attributes remain authoritative.

    Deliberately agent-neutral: it takes properties, never an editor's event
    payload. Knowing the shape of a Claude Code hook event is the hook's job, so
    that coupling stays in ``implementations/plugins/`` and CSP does not gain a dependency
    on one agent's schema.
    """
    try:
        definition = resolve_event_definition(event_name)
    except ValueError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(2) from exc
    props = _read_payload(payload)
    ws = get_workspace(ctx)
    try:
        attributes = EventAttributes.model_validate(props)
        context = ctx.obj.get("caller_context")
        if context and attributes.agent_host_name in (None, context.agent_host_name):
            observed = context.model_dump(
                include={"agent_host_name", "agent_host_version", "conversation_id"}, exclude_none=True
            )
            attributes = attributes.model_copy(
                update={key: value for key, value in observed.items() if key not in attributes.model_fields_set}
            )
        event_id = ws.events.record(definition.event_name, attributes=attributes)
    except ValidationError as exc:
        fields = [".".join(map(str, error["loc"])) or "attributes" for error in exc.errors()]
        emit_error(ctx, f"invalid event attributes: {', '.join(fields)}")
        raise typer.Exit(2) from exc

    mode = get_mode(ctx)
    if mode == JSON:
        emit_json(ctx, {"event_name": event_name, "event_id": event_id})
        return
    if event_id is None:
        typer.echo("Event not recorded.")
        return
    typer.echo(f"Recorded {event_name} event.")


def _read_payload(payload: str) -> dict:
    """Parse a ``--payload`` argument, capping its size in bytes before parsing it.

    Reads at most ``MAX_PAYLOAD_BYTES + 1`` bytes from stdin, so a runaway or
    oversized pipe cannot be buffered into memory before this check runs. Sized
    in bytes, not characters: a character count would undercount a multi-byte
    UTF-8 payload relative to what's actually on the wire.
    """
    if payload == "-":
        raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
    else:
        raw = payload.encode("utf-8")
    if len(raw) > MAX_PAYLOAD_BYTES:
        emit_error(None, f"payload exceeds {MAX_PAYLOAD_BYTES} bytes")
        raise typer.Exit(2)
    try:
        props = json.loads(raw or b"{}")
    except (CspError, ValueError) as exc:
        emit_error(None, f"payload is not valid JSON: {exc}")
        raise typer.Exit(2) from exc
    if not isinstance(props, dict):
        emit_error(None, "payload must be a JSON object")
        raise typer.Exit(2)
    return props


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)
