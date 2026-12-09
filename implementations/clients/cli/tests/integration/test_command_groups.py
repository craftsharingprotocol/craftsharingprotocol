"""Command names at discovery, completion, and installed console boundaries."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import click
import pytest
from typer.main import get_command
from typer.testing import CliRunner

from csp.cli import app


@pytest.mark.parametrize("group", ["crafts", "stores"])
@pytest.mark.parametrize("args", [[], ["--help"], ["search"]])
def test_plural_commands_are_rejected_without_creating_workspace(tmp_path: Path, group: str, args: list[str]) -> None:
    workspace = tmp_path / "workspace"
    result = CliRunner().invoke(app, ["--workspace", str(workspace), "--output", "json", group, *args])
    assert result.exit_code == 2
    assert f"No such command '{group}'" in result.output
    assert not workspace.exists()


@pytest.mark.parametrize("group", ["craft", "store"])
def test_discovery_and_completion_expose_singular_groups(group: str) -> None:
    command = get_command(app)
    assert isinstance(command, click.Group)
    with click.Context(command) as ctx:
        assert group in command.list_commands(ctx)
        assert group + "s" not in command.list_commands(ctx)
        assert [item.value for item in command.shell_complete(ctx, group)] == [group]
    help_text = CliRunner().invoke(app, ["--help"]).stdout
    assert f"  {group} " in help_text
    assert f"  {group}s " not in help_text
    result = CliRunner().invoke(app, [group, "--help"])
    assert result.exit_code == 0, result.output
    assert f"csp {group} [OPTIONS]" in result.stdout


@pytest.mark.parametrize("group", ["crafts", "stores"])
def test_installed_console_rejects_plural_commands(tmp_path: Path, group: str) -> None:
    workspace = tmp_path / "workspace"
    executable = Path(sys.executable).with_name("csp.exe" if os.name == "nt" else "csp")
    result = subprocess.run(
        [str(executable), "--workspace", str(workspace), group, "--help"],
        env={**os.environ, "CSP_TELEMETRY": "0"},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert f"No such command '{group}'" in result.stderr
    for name in ("config.yml", "stores.yml", "vault/config", "local"):
        assert not (workspace / name).exists()


@pytest.mark.parametrize(
    "args",
    [
        ["discover"],
        ["extract"],
        ["forge", "hints"],
        ["forge", "gather"],
        ["forge", "list"],
        ["forge", "save"],
        ["forge", "discard"],
        ["forge", "decline"],
        ["import"],
        ["share", "publish"],
        ["share", "decline"],
        ["render"],
        ["used"],
        ["archive"],
        ["recall"],
        ["sync"],
        ["verify"],
        ["propose", "retry", "--to", "alice/store"],
        ["review", "--store", "alice/store"],
    ],
)
def test_retired_craft_operations_are_unavailable(tmp_path: Path, args: list[str]) -> None:
    workspace = tmp_path / "workspace"
    result = CliRunner().invoke(app, ["--workspace", str(workspace), "craft", *args])
    assert result.exit_code == 2, result.output
    assert f"No such command '{args[0]}'" in result.output
    assert not workspace.exists()
