"""Resolve a registered command path from argv without retaining argument values.

This is the privacy boundary for ``csp.operation.completed``: it reports which command
ran, never what it was given. Nothing here may start returning argument values.
"""

from __future__ import annotations

from collections.abc import Sequence

import click
import typer
from typer.main import get_command


def resolve_command_path(app: typer.Typer, args: Sequence[str]) -> str:
    """Return the registered command path without retaining argument values."""
    command: click.Command = get_command(app)
    remaining = list(args)
    parts: list[str] = []

    while isinstance(command, click.Group):
        try:
            ctx = command.make_context(command.name or "csp", remaining, resilient_parsing=True)
            if not parts:
                eager_flag = next(
                    (
                        p.name
                        for p in ctx.command.params
                        if p.name is not None and getattr(p, "is_eager", False) and ctx.params.get(p.name)
                    ),
                    None,
                )
                if eager_flag:
                    ctx.close()
                    return eager_flag
            protected = list(getattr(ctx, "_protected_args", ()))
            remaining = [*protected, *ctx.args]
            if not remaining:
                ctx.close()
                break
            name, next_command, remaining = command.resolve_command(ctx, remaining)
            ctx.close()
        except (click.ClickException, TypeError, ValueError):
            return "unknown"
        if name is None or next_command is None:
            return "unknown"
        parts.append(name)
        command = next_command

    return " ".join(parts) if parts else "help"
