"""Top-level Typer application for the CSP CLI."""

# Import output first so NO_COLOR is set before Rich/Typer render anything.
from csp.commands.output import DEBUG_REQUESTED, LOG_FMT, MODE, RICH_MARKUP, WORKSPACE, WORKSPACE_OVERRIDE  # noqa: I001

import inspect
import json
import logging
import os
import sys
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path

import click
import typer
from typer.core import TyperCommand, TyperGroup

from csp.commands._startup import (
    GLOBAL_FLAG_OPTIONS,
    GLOBAL_VALUE_OPTIONS,
    invocation_preserves_workspace,
    preserves_workspace,
)
from csp.commands._lazy import LazyTyperGroup
from csp.workspace.root import default_root, logs_path


def _parse_group_args(self: TyperGroup, ctx: click.Context, args: list[str]) -> list[str]:
    if not args and self.no_args_is_help and not ctx.resilient_parsing:
        args = ["--help"]
    return click.Group.parse_args(self, ctx, args)


def _group_usage(self: TyperGroup, ctx: click.Context) -> list[str]:
    pieces = click.Command.collect_usage_pieces(self, ctx)
    if self.list_commands(ctx):
        command = "[COMMAND]" if self.invoke_without_command and not self.no_args_is_help else "COMMAND"
        pieces.append(f"{command} [ARGS]...")
    return pieces


def _format_help(self: click.Command, ctx: click.Context, formatter: click.HelpFormatter) -> None:
    """Render compact help from the command's parameter and group metadata."""
    _metadata_only.set(True)
    if self.help:
        formatter.write(
            click.wrap_text(
                inspect.cleandoc(self.help).partition("\f")[0], width=formatter.width, preserve_paragraphs=True
            )
            + "\n"
        )
    formatter.write_paragraph()
    formatter.write("Usage\n")
    with formatter.indentation():
        formatter.write_usage(ctx.command_path, " ".join(self.collect_usage_pieces(ctx)), prefix="")

    sections: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    if isinstance(self, click.Group):
        for name in self.list_commands(ctx):
            command = (
                self.get_help_command(ctx, name) if isinstance(self, LazyTyperGroup) else self.get_command(ctx, name)
            )
            if command and not command.hidden:
                title = getattr(command, "rich_help_panel", None) or "COMMANDS"
                sections[title].append((name, command.get_short_help_str(limit=1000)))

    root = ctx.find_root()
    global_names = {*GLOBAL_VALUE_OPTIONS, *GLOBAL_FLAG_OPTIONS}
    for param in self.get_params(ctx):
        if getattr(param, "hidden", False):
            continue
        record = param.get_help_record(ctx)
        if record:
            title = "ARGUMENTS" if isinstance(param, click.Argument) else "OPTIONS"
            if isinstance(param, click.Option) and root is ctx and global_names.intersection(param.opts):
                title = "GLOBAL OPTIONS"
            sections[title].append(record)
    if root is not ctx:
        for param in root.command.get_params(root):
            if isinstance(param, click.Option) and global_names.intersection(param.opts):
                record = param.get_help_record(root)
                if record:
                    sections["GLOBAL OPTIONS"].append(record)
    option_sections = ("GLOBAL OPTIONS", "OPTIONS") if root is ctx else ("OPTIONS", "GLOBAL OPTIONS")
    for title in (
        "COMMANDS",
        "SYSTEM COMMANDS",
        "INSPECTION COMMANDS",
        "OTHER COMMANDS",
        "ARGUMENTS",
        *option_sections,
    ):
        if title in sections:
            formatter.write_paragraph()
            formatter.write(f"{title}\n")
            with formatter.indentation():
                formatter.write_dl(sections[title])
    if self.epilog:
        formatter.write_paragraph()
        formatter.write(
            click.wrap_text(inspect.cleandoc(self.epilog), width=formatter.width, preserve_paragraphs=True) + "\n"
        )


# Typer has separate rich and plain entry points for both commands and groups.
TyperCommand.format_help = _format_help
TyperGroup.format_help = _format_help
TyperGroup.parse_args = _parse_group_args
TyperGroup.collect_usage_pieces = _group_usage

from csp import __version__  # noqa: E402
from csp.commands import register_all  # noqa: E402
from csp.workspace import Workspace  # noqa: E402

app = typer.Typer(
    name="csp",
    help="Find, create, and share reusable crafts.",
    no_args_is_help=True,
    invoke_without_command=True,
    context_settings={"max_content_width": 120},
    rich_markup_mode=RICH_MARKUP,
    epilog=('\b\nExamples\n  csp status\n  csp craft search "retry"\n  csp sessions list --unprocessed'),
)


def _configure_logging(workspace_root: Path, *, verbose: bool = False) -> None:
    """Route all csp.* logs to files in *workspace_root*, never to stderr.

    Always active (not just in --debug mode) so JSON-outputting commands
    never leak log lines into stdout/stderr.

    - logs/csp_debug.log  receives DEBUG+ (only when verbose=True or CSP_DEBUG set)
    - logs/csp_err.log    receives WARNING+ always
    """
    logger = logging.getLogger("csp")
    logger.propagate = False  # never let logs reach the root StreamHandler
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    try:
        logs_dir = logs_path(workspace_root)
        logs_dir.mkdir(parents=True, exist_ok=True)
        # Error log — always written so warnings are never lost or leaked to stderr.
        err_handler = logging.FileHandler(logs_dir / "csp_err.log", mode="a", encoding="utf-8")
        err_handler.setLevel(logging.WARNING)
        err_handler.setFormatter(LOG_FMT)
        logger.addHandler(err_handler)

        if verbose:
            debug_handler = logging.FileHandler(logs_dir / "csp_debug.log", mode="a", encoding="utf-8")
            debug_handler.setLevel(logging.DEBUG)
            debug_handler.setFormatter(LOG_FMT)
            logger.addHandler(debug_handler)
    except OSError:
        logger.addHandler(logging.NullHandler())


logging.getLogger("csp").addHandler(logging.NullHandler())
logging.getLogger("csp").propagate = False
_verbose_env = os.environ.get("CSP_DEBUG", "") not in ("", "0", "false", "no")
_metadata_only: ContextVar[bool] = ContextVar("cli_metadata_only", default=False)


@app.callback()
def main(
    ctx: typer.Context,
    output: str = typer.Option(
        MODE,
        "--output",
        metavar="FORMAT",
        help="Output format: rich, plain, json",
    ),
    workspace: Path = typer.Option(
        default_root(),
        "--workspace",
        envvar="CSP_WORKSPACE",
        help="Workspace directory",
    ),
    debug: bool = typer.Option(
        False,
        "--debug",
        help="Write debug logs",
    ),
    user_uri: str | None = typer.Option(
        None,
        "--user-uri",
        metavar="USER_URI",
        help="Override user (env: CSP_USER_URI)",
    ),
    version: bool = typer.Option(
        False,
        "--version",
        help="Show installed package version",
        is_eager=True,
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        help="Include installation details with --version",
    ),
    channel: bool = typer.Option(
        False,
        "--channel",
        help="Show release channel",
        is_eager=True,
    ),
) -> None:
    """Craft Sharing Protocol CLI."""
    if verbose and not version:
        raise click.UsageError("--verbose requires --version.")
    if version:
        _metadata_only.set(True)
        if verbose:
            from csp.providers.installation import installation_details

            try:
                details = installation_details()
            except (OSError, ValueError, TypeError) as exc:
                raise click.ClickException(f"Could not read installation metadata: {exc}") from exc
            typer.echo(json.dumps(details) if output == "json" else "\n".join(f"{k}: {v}" for k, v in details.items()))
        else:
            typer.echo(json.dumps({"version": __version__}) if output == "json" else __version__)
        raise typer.Exit()
    if channel:
        _metadata_only.set(True)
        from csp.workspace.env import resolve_plugin_root
        from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider

        root = resolve_plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT"))
        typer.echo(PluginsFileSystemProvider().channel(root) if root else "")
        raise typer.Exit()
    effective_workspace = WORKSPACE_OVERRIDE or workspace
    user_id_override = None
    identity_input = user_uri if user_uri is not None else os.environ.get("CSP_USER_URI")
    if identity_input is not None:
        from csp_sdk.model import CspError, UserUri

        source = "--user-uri" if user_uri is not None else "$CSP_USER_URI"
        try:
            user_id_override = UserUri(identity_input)
        except CspError as exc:
            raise typer.BadParameter(f"invalid {source} {identity_input!r}: {exc}")
    ctx.ensure_object(dict)
    ctx.obj["output"] = output
    ws = Workspace(root=effective_workspace, user_id_override=user_id_override)
    opened: set[Path] = set()

    def open_workspace(selected: Workspace) -> None:
        root = selected.root.expanduser().resolve()
        if root in opened:
            return
        preserve = invocation_preserves_workspace(ctx.meta, sys.argv[1:])
        try:
            ctx.with_resource(selected.inspect() if preserve else selected.access())
        except (OSError, ValueError) as exc:
            from csp.commands.output import emit_error

            emit_error(ctx, exc)
            raise SystemExit(1) from exc
        opened.add(root)
        if not preserve:
            _configure_logging(root, verbose=ctx.obj.get("debug", False) or _verbose_env)

    ctx.obj["workspace"] = ws
    ctx.obj["open_workspace"] = open_workspace
    ctx.obj["debug"] = debug or DEBUG_REQUESTED
    from csp.ops.analytics.context import environment_context

    ctx.obj["caller_context"] = environment_context(__version__, os.environ)


register_all(app)


def run() -> None:
    """Run the installed CLI and record the invocation as a local analytics event."""
    from csp_sdk.errors import OperationError

    from csp.commands.output import emit_error
    from csp.ops.analytics.command_path import resolve_command_path

    try:
        command = resolve_command_path(app, sys.argv[1:])
    except Exception:  # noqa: S110
        command = "unknown"
    exit_code = 1
    _metadata_only.set(False)
    try:
        if MODE == "json":
            try:
                result = app(standalone_mode=False)
            except click.ClickException as exc:
                emit_error(None, exc.format_message())
                raise SystemExit(exc.exit_code) from exc
            except click.Abort as exc:
                emit_error(None, "Aborted.")
                raise SystemExit(1) from exc
            if isinstance(result, int):
                raise SystemExit(result)
        else:
            app()
        exit_code = 0
    except OperationError as exc:
        emit_error(None, exc)
        raise SystemExit(1) from exc
    except SystemExit as exc:
        exit_code = 0 if exc.code in (0, None) else (exc.code if isinstance(exc.code, int) else 1)
        raise
    except Exception as exc:
        try:
            from csp import __version__
            from csp.ops.analytics.context import environment_context

            if not preserves_workspace(sys.argv[1:]):
                ws = Workspace(root=WORKSPACE)
                with ws.access():
                    ws.events.record_error(exc, command=command, context=environment_context(__version__, os.environ))
        except Exception:  # noqa: S110
            pass
        raise
    finally:
        if not _metadata_only.get() and not preserves_workspace(sys.argv[1:]):
            try:
                _record_invocation(command, success=exit_code == 0)
            except Exception:  # noqa: S110
                pass


def _record_invocation(command: str, *, success: bool) -> None:
    """Record one invocation locally and schedule pending background delivery."""
    from csp.ops.analytics.reject import OPERATION_EXCLUSIONS

    if command in OPERATION_EXCLUSIONS:
        return

    from csp import __version__
    from csp.ops.analytics.context import environment_context
    from csp.workspace import Workspace

    context = environment_context(__version__, os.environ)
    ws = Workspace(root=WORKSPACE)
    with ws.access():
        from csp.formats.events import EventAttributes

        events = ws.events
        events.record(
            "csp.operation.completed",
            attributes=EventAttributes(
                **context.model_dump(exclude_none=True), operation_name=command, operation_success=success
            ),
        )
        events.start_sender_if_due()


if __name__ == "__main__":
    run()
