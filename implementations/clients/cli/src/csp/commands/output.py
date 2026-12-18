"""Global output settings and command rendering.

Import before Rich or Typer so ``NO_COLOR`` applies to their output.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Literal

from csp.commands._startup import (
    JSON,
    PLAIN,
    debug_requested,
    resolve_mode,
    resolve_workspace,
    resolve_workspace_override,
    strip_global_argv,
)

_argv = sys.argv[1:]

MODE: str = resolve_mode(_argv, os.environ)

# Pre-detect global flags before stripping so cli.py honours them regardless of position.
DEBUG_REQUESTED: bool = debug_requested(_argv)

WORKSPACE_OVERRIDE: Path | None = resolve_workspace_override(_argv)

# Single resolution of the CSP workspace directory. Precedence: --workspace flag > $CSP_WORKSPACE > ~/.csp
WORKSPACE: Path = resolve_workspace(WORKSPACE_OVERRIDE, os.environ)

# Strip the pre-detected globals so Click leaf commands never see them.
sys.argv[1:] = strip_global_argv(_argv)

# Data we render (gh usernames, craft names, etc.) can contain lone unicode
# surrogates on some platforms (e.g. from surrogateescape-decoded env/argv
# bytes). Without this, writing such a string to stdout/stderr raises
# UnicodeEncodeError and crashes the whole command instead of just showing an
# odd-looking character.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="backslashreplace")

if MODE in (PLAIN, JSON):
    os.environ["NO_COLOR"] = "1"

# Typer kwarg: None disables Rich panels/box-drawing, "rich" enables them.
RICH_MARKUP: Literal["markdown", "rich"] | None = None if MODE in (PLAIN, JSON) else "rich"


def emit_json(ctx: object, data: Any) -> None:
    """Emit *data* as JSON: compact in JSON mode, indented otherwise.

    Accepts plain dicts/lists or pydantic BaseModel instances.
    """
    import typer

    if hasattr(data, "model_dump"):
        data = data.model_dump(by_alias=True)

    if get_mode(ctx) == JSON:
        typer.echo(json.dumps(data, separators=(",", ":")))
    else:
        typer.echo(json.dumps(data, indent=2))


def get_mode(ctx: object) -> str:
    """Read the output mode from a Typer/Click context chain."""
    import click

    c: click.Context | None = ctx if isinstance(ctx, click.Context) else None
    while c is not None:
        if isinstance(c.obj, dict) and "output" in c.obj:
            return c.obj["output"]
        c = c.parent
    return MODE


def emit_error(ctx: object, error: Exception | str, **context: Any) -> None:
    """Render an expected command failure through the SDK's error presentation."""
    import click
    import typer
    from csp_sdk.errors import OperationError

    from csp.ops.results import error_document, error_notes, error_text

    if ctx is None:
        ctx = click.get_current_context(silent=True)
    if isinstance(error, OperationError):
        # Only log diagnostic facts, not exception text, resource paths, or invocation notes.
        details = error.public_data()
        diagnostic = {
            key: details[key] for key in ("reason", "retry_after", "diagnostic_id", "backend") if key in details
        }
        command = ctx.command_path if isinstance(ctx, click.Context) else "csp"
        logging.getLogger(__name__).debug("%s failed: %s", command, json.dumps({"code": error.code, **diagnostic}))
    notes = error_notes(error)
    if get_mode(ctx) == JSON:
        emit_json(ctx, {"error": error_document(error), **({"notes": notes} if notes else {}), **context})
    else:
        typer.echo(f"ERROR: {error_text(error)}", err=True)
        for note in notes:
            typer.echo(note, err=True)


LOG_FMT = logging.Formatter(
    "%(asctime)s %(levelname)-5s %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


def apply_global_overrides(
    ctx: object,
    output: str,
    debug: bool,
    workspace_root: Path | None = None,
) -> None:
    """Apply root-level option overrides from a subcommand callback.

    Called by every sub-app callback so that ``--output``, ``--debug``,
    and ``--workspace`` are accepted at any position in the command line.
    """
    import click

    c: click.Context | None = ctx if isinstance(ctx, click.Context) else None
    if c is None:
        return
    c.ensure_object(dict)

    if output != MODE:
        c.obj["output"] = output

    effective_workspace = workspace_root or WORKSPACE_OVERRIDE
    if effective_workspace is not None:
        from csp.workspace import Workspace

        existing = c.obj.get("workspace")
        user_id_override = existing.user_id_override if isinstance(existing, Workspace) else None
        c.obj["workspace"] = Workspace(root=effective_workspace, user_id_override=user_id_override)

    if debug or DEBUG_REQUESTED:
        c.obj["debug"] = True
