"""Load Typer command implementations through Click's group discovery API."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from difflib import get_close_matches

import click
import typer
from typer.core import TyperCommand, TyperGroup

from csp.commands._startup import INVOCATION_ARGS_KEY

LazyFactory = Callable[[], click.Command]


@dataclass(frozen=True)
class _CommandWithSummary:
    load: LazyFactory
    summary: click.Command

    def __call__(self) -> click.Command:
        return self.load()


class LazyTyperGroup(TyperGroup):
    """Resolve factories on demand with optional explicit help ordering."""

    lazy_groups: dict[str, LazyFactory] = {}
    lazy_commands: dict[str, LazyFactory] = {}
    help_order: tuple[str, ...] = ()

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        """Record the root invocation's arguments for the startup workspace policy."""
        ctx.meta.setdefault(INVOCATION_ARGS_KEY, list(args))
        return super().parse_args(ctx, args)

    def list_commands(self, ctx: click.Context) -> list[str]:
        eager = [
            name
            for name in super().list_commands(ctx)
            if name not in self.lazy_groups and name not in self.lazy_commands
        ]
        commands = [*self.lazy_groups, *eager, *self.lazy_commands]
        return [name for name in self.help_order if name in commands] + [
            name for name in commands if name not in self.help_order
        ]

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        if cmd_name not in self.commands:
            factory = self.lazy_groups.get(cmd_name) or self.lazy_commands.get(cmd_name)
            if factory is not None:
                self.commands[cmd_name] = factory()
        return super().get_command(ctx, cmd_name)

    def get_help_command(self, ctx: click.Context, name: str) -> click.Command | None:
        factory = self.lazy_groups.get(name) or self.lazy_commands.get(name)
        if isinstance(factory, _CommandWithSummary):
            return factory.summary
        return self.get_command(ctx, name)

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        # Typer's suggestions inspect only the eagerly loaded command cache.
        try:
            return click.Group.resolve_command(self, ctx, args)
        except click.UsageError as error:
            if self.suggest_commands and args:
                matches = get_close_matches(args[0], self.list_commands(ctx))
                if matches:
                    suggestions = ", ".join(f"{name!r}" for name in matches)
                    error.message = f"{error.message.rstrip('.')}. Did you mean {suggestions}?"
            raise


def lazy_group(
    groups: dict[str, LazyFactory],
    *,
    commands: dict[str, LazyFactory] | None = None,
    help_order: tuple[str, ...] = (),
) -> type[LazyTyperGroup]:
    """Bind factories to the group class that Typer constructs for each invocation."""
    return type(
        "_BoundLazyTyperGroup",
        (LazyTyperGroup,),
        {"lazy_groups": groups, "lazy_commands": commands or {}, "help_order": help_order},
    )


def lazy_app(
    name: str,
    module_path: str,
    *,
    help: str | None = None,
    short_help: str | None = None,
    rich_help_panel: str | None = None,
    hidden: bool = False,
) -> LazyFactory:
    """Import a sub-app and apply its parent registration's help metadata."""

    def load() -> click.Command:
        from typer.main import get_group

        # add_typer always creates a group, including single-command sub-apps.
        command = get_group(importlib.import_module(module_path).app)
        command.name = name
        command.hidden = hidden
        if help is not None:
            command.help = help
        if short_help is not None:
            command.short_help = short_help
        if rich_help_panel is not None:
            command.rich_help_panel = rich_help_panel
        return command

    if help is None and short_help is None:
        return load
    return _CommandWithSummary(
        load, TyperCommand(name, help=help, short_help=short_help, rich_help_panel=rich_help_panel, hidden=hidden)
    )


def lazy_command(module_path: str, attr: str, *, name: str, help: str | None = None) -> LazyFactory:
    """Import a bare command callback without adding root completion options."""

    def load() -> click.Command:
        from typer.main import get_command

        app = typer.Typer(add_completion=False)
        app.command(name, help=help)(getattr(importlib.import_module(module_path), attr))
        return get_command(app)

    if help is None:
        return load
    return _CommandWithSummary(load, click.Command(name, help=help))
