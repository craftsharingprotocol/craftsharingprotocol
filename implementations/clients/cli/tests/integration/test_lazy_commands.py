"""CLI startup and command discovery through lazy Typer groups."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import click
import pytest

from csp.commands._lazy import lazy_app, lazy_command, lazy_group


def test_discovery_preserves_order_and_loads_each_factory_once() -> None:
    loaded = []

    def load(name: str) -> click.Command:
        loaded.append(name)
        return click.Command(name)

    cls = lazy_group({"group": lambda: load("group")}, commands={"alias": lambda: load("alias")})
    group = cls(name="root", commands={"local": click.Command("local")})
    with click.Context(group) as ctx:
        assert group.list_commands(ctx) == ["group", "local", "alias"]
        assert loaded == []
        assert group.get_command(ctx, "missing") is None
        first = group.get_command(ctx, "alias")
        assert group.get_command(ctx, "alias") is first
        assert loaded == ["alias"]
        assert group.list_commands(ctx) == ["group", "local", "alias"]
        assert [item.value for item in group.shell_complete(ctx, "g")] == ["group"]
        assert loaded == ["alias", "group"]


def test_factory_failures_propagate() -> None:
    def broken() -> click.Command:
        raise ImportError("command dependency missing")

    group = lazy_group({"broken": broken})(name="root")
    with click.Context(group) as ctx, pytest.raises(ImportError, match="command dependency missing"):
        group.get_command(ctx, "broken")


def test_explicit_order_preserves_lazy_loading_and_unlisted_commands() -> None:
    loaded = []

    def load(name: str) -> click.Command:
        loaded.append(name)
        return click.Command(name)

    group = lazy_group(
        {"group": lambda: load("group")},
        commands={"alias": lambda: load("alias")},
        help_order=("local", "alias", "missing"),
    )(name="root", commands={"local": click.Command("local"), "other": click.Command("other")})
    with click.Context(group) as ctx:
        assert group.list_commands(ctx) == ["local", "alias", "group", "other"]
        assert loaded == []
        group.get_command(ctx, "alias")
        group.get_command(ctx, "group")
        assert group.list_commands(ctx) == ["local", "alias", "group", "other"]
        assert loaded == ["alias", "group"]


def test_help_summaries_do_not_load_implementations() -> None:
    group = lazy_group(
        {"group": lazy_app("group", "missing.module", help="Group help", rich_help_panel="SYSTEM COMMANDS")},
        commands={"alias": lazy_command("missing.module", "callback", name="alias", help="Alias help")},
    )(name="root")
    with click.Context(group) as ctx:
        summary = group.get_help_command(ctx, "group")
        assert summary is not None
        assert summary.get_short_help_str() == "Group help"
        assert getattr(summary, "rich_help_panel") == "SYSTEM COMMANDS"
        alias = group.get_help_command(ctx, "alias")
        assert alias is not None
        assert alias.get_short_help_str() == "Alias help"
        assert group.commands == {}
        with pytest.raises(ModuleNotFoundError, match="missing"):
            group.get_command(ctx, "group")


def test_help_without_registration_metadata_loads_the_command() -> None:
    hidden = click.Command("hidden", hidden=True)
    group = lazy_group({"hidden": lambda: hidden})(name="root")
    with click.Context(group) as ctx:
        assert group.get_help_command(ctx, "hidden") is hidden
        assert group.get_help_command(ctx, "missing") is None


def test_registered_summaries_match_loaded_commands() -> None:
    from typer.main import get_command

    from csp.cli import app

    group = get_command(app)
    with click.Context(group) as ctx:
        for name in group.list_commands(ctx):
            summary = group.get_help_command(ctx, name)
            command = group.get_command(ctx, name)
            assert summary.get_short_help_str(limit=1000) == command.get_short_help_str(limit=1000)
            assert summary.hidden == command.hidden
            assert getattr(summary, "rich_help_panel", None) == getattr(command, "rich_help_panel", None)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], []),
        (["--help"], []),
        (["config", "--help"], ["csp.commands.config_cmd"]),
        (["--channel"], []),
        (["config", "get"], ["csp.commands.config_cmd"]),
        (
            ["craft", "search", "--help"],
            ["csp.commands.crafts_rpc_cmd", "csp.commands.search_cmd"],
        ),
    ],
)
def test_startup_does_not_import_unrelated_commands(tmp_path: Path, args: list[str], expected: list[str]) -> None:
    code = """
import importlib.abc
import json
import sys

class BlockUnrelatedCommands(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname in {"csp.commands.analytics_cmd", "csp.commands.usage_cmd", "csp.commands.validate_cmd"}:
            raise ImportError("Unrelated command imported: " + fullname)

args = json.loads(sys.argv[1])
sys.argv = ["csp", *args]
sys.meta_path.insert(0, BlockUnrelatedCommands())
from csp.cli import run
if args:
    try:
        run()
    except SystemExit as error:
        assert error.code in (None, 0), error.code
loaded = sorted(name for name in sys.modules if name.startswith("csp.commands.") and name.endswith("_cmd"))
print("LOADED=" + json.dumps(loaded))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, json.dumps(args)],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "CSP_WORKSPACE": str(tmp_path),
            "CSP_USER_URI": "github.com/test-user",
            "CSP_TELEMETRY": "0",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.split("LOADED=", 1)[1]) == expected
