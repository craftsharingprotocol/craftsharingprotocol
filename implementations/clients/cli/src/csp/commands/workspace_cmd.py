"""Upgrade the workspace format."""

from __future__ import annotations

import shlex
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workspace import get_workspace

if TYPE_CHECKING:
    from csp.workspace.providers.workspace_upgrade_fs import UpgradePlan

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


def _plan_or_upgrade(root: Path, *, check: bool) -> UpgradePlan:
    from csp.workspace.providers.workspace_upgrade_fs import WorkspaceUpgradeFileSystemProvider

    provider = WorkspaceUpgradeFileSystemProvider(root)
    return provider.plan() if check else provider.upgrade()


@app.command("upgrade")
def upgrade_cmd(
    ctx: typer.Context,
    check: bool = typer.Option(False, "--check", help="List the conversions without changing files"),
) -> None:
    """Convert the workspace to this CLI's format.

    --check describes each conversion and changes nothing. Originals of changed
    files are kept under .backups/workspace/; there is no restore command. An
    interrupted upgrade is restored before retrying. A current workspace is left
    unchanged.
    """
    try:
        plan = _plan_or_upgrade(get_workspace(ctx, access=False).root, check=check)
    except (OSError, ValueError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc
    apply = ("csp", "--workspace", plan.workspace, "workspace", "upgrade")
    after = (
        f"The workspace then records format {plan.target_version}. CSP CLIs that support only"
        f" format {plan.workspace_version} refuse it."
    )
    if get_mode(ctx) == JSON:
        emit_json(
            ctx,
            {
                **asdict(plan),
                "applied": not check,
                **({"after": after} if plan.steps else {}),
                **({"apply_command": list(apply)} if check and (plan.steps or plan.recovery) else {}),
            },
        )
        return
    typer.echo(f"Workspace: {plan.workspace}")
    if plan.recovery is not None:
        restored = (
            f"{len(plan.recovery.files)} files from {plan.recovery.backup},"
            f" returning the workspace to format {plan.recovery.restores_version}"
        )
        typer.echo(
            f"An interrupted upgrade will be undone first: {restored}."
            if check
            else f"Undid the interrupted upgrade: restored {restored}."
        )
    if not plan.steps:
        typer.echo(f"Workspace format {plan.target_version} is current.")
        if check and plan.recovery is not None:
            typer.echo(f"Nothing was changed. To apply, run: {shlex.join(apply)}")
        return
    for step in plan.steps:
        typer.echo(f"Format {step.source} to {step.target}: {step.description}")
        typer.echo(f"  Files: {', '.join(step.paths)}")
    if check:
        typer.echo(after)
        typer.echo(f"Originals of changed files will be kept under {plan.backup_dir}. There is no restore command.")
        typer.echo(f"Nothing was changed. To apply, run: {shlex.join(apply)}")
    else:
        typer.echo(f"Upgraded workspace format {plan.workspace_version} to {plan.target_version}. {after}")
        typer.echo(f"Originals of changed files are kept under {plan.backup_dir}.")
