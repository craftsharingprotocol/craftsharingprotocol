"""Typer CliRunner smoke tests for the CSP CLI."""

from __future__ import annotations

import json
import re
import unittest.mock as mock
from pathlib import Path

import click
import pytest
import typer
from click.testing import CliRunner as ClickRunner
from csp_sdk.model.errors import InvalidDataError
from typer.core import TyperCommand, TyperGroup
from typer.testing import CliRunner

from csp.cli import app
from csp.providers.github.host import GitHubHostProvider
from csp.workspace.providers._io import write_text_atomic as safe_write_text
from csp_cli_tools.command_reference import build_cli_reference_pages

runner = CliRunner()


# ---------------------------------------------------------------------------
# --help exits 0 for every subcommand
# ---------------------------------------------------------------------------


def test_root_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "validate" in result.output


def test_craft_help_and_generated_references_follow_workflow_order() -> None:
    result = runner.invoke(app, ["craft", "--help"])
    assert result.exit_code == 0, result.output
    commands = result.output.split("\nCOMMANDS\n", 1)[1].split("\nOPTIONS\n", 1)[0]
    expected = [
        "search",
        "list",
        "show",
        "preferences",
        "candidates",
        "create",
        "stage",
        "clean",
        "audit",
        "publish",
        "update",
        "declines",
        "deprecate",
        "undeprecate",
        "delete",
        "revisions",
    ]
    assert re.findall(r"^  (\w+)\s{2,}", commands, re.MULTILINE) == expected

    page = build_cli_reference_pages()["craft.md"]
    assert re.findall(r"^## `csp craft (\w+)`$", page, re.MULTILINE) == expected
    table = page.split("\n## `", 1)[0]
    assert re.findall(r"^\| \[`(\w+)`\]", table, re.MULTILINE) == expected


@pytest.mark.parametrize("command", ["list", "grant", "revoke"])
def test_access_commands_are_unavailable(command: str) -> None:
    result = runner.invoke(app, ["access", command])
    assert result.exit_code == 2
    assert "No such command 'access'" in result.output


@pytest.mark.parametrize("markup", [None, "rich"])
def test_bare_command_groups_show_help(markup) -> None:
    cli = typer.main.get_command(app)
    cli.rich_markup_mode = markup

    def check_groups(command, path: list[str]) -> None:
        if not isinstance(command, TyperGroup):
            return
        if command.no_args_is_help:
            implicit = ClickRunner().invoke(cli, path)
            explicit = ClickRunner().invoke(cli, [*path, "--help"])
            assert implicit.exit_code == explicit.exit_code == 0, (path, implicit.output)
            assert implicit.stdout == explicit.stdout, path
            assert "\nUsage\n" in implicit.stdout, path
            assert implicit.stderr == "", path
        with click.Context(command) as ctx:
            for name in command.list_commands(ctx):
                child = command.get_command(ctx, name)
                assert child is not None
                check_groups(child, [*path, name])

    check_groups(cli, [])


@pytest.mark.parametrize("markup", [None, "rich"])
@pytest.mark.parametrize("width", [60, 80])
def test_help_is_compact_and_groups_commands(markup, width: int) -> None:
    cli = typer.main.get_command(app)
    assert isinstance(cli, TyperGroup)
    cli.rich_markup_mode = markup
    result = ClickRunner().invoke(cli, ["--help"], terminal_width=width)

    assert result.exit_code == 0, result.output
    assert result.output.startswith("Find, create, and share reusable crafts.\n")
    headings = [
        "Usage",
        "COMMANDS",
        "SYSTEM COMMANDS",
        "INSPECTION COMMANDS",
        "GLOBAL OPTIONS",
        "OPTIONS",
        "Examples",
    ]
    assert [line for line in result.output.splitlines() if line in headings] == headings
    assert not re.search(r"^[A-Za-z][A-Za-z ]*:$", result.output, re.MULTILINE)
    for section, following, names in (
        ("COMMANDS", "SYSTEM COMMANDS", ["craft", "store", "sessions"]),
        ("SYSTEM COMMANDS", "INSPECTION COMMANDS", ["init", "status", "servers", "config", "workspace", "telemetry"]),
        ("INSPECTION COMMANDS", "GLOBAL OPTIONS", ["validate", "schema", "usage"]),
    ):
        content = result.output.split(f"\n{section}\n", 1)[1].split(f"\n{following}\n", 1)[0]
        assert re.findall(r"^  (\w+)\s{2,}", content, re.MULTILINE) == names
    global_options = result.output.split("\nGLOBAL OPTIONS\n", 1)[1].split("\nOPTIONS\n", 1)[0]
    options = result.output.split("\nOPTIONS\n", 1)[1].split("\nExamples\n", 1)[0]
    assert re.findall(r"^  (--[\w-]+)", global_options, re.MULTILINE) == ["--output", "--workspace", "--debug"]
    assert re.findall(r"^  (--[\w-]+)", options, re.MULTILINE) == [
        "--user-uri",
        "--version",
        "--verbose",
        "--channel",
        "--install-completion",
        "--show-completion",
        "--help",
    ]
    assert "csp sessions list --unprocessed" in result.output
    assert "Use 'csp COMMAND --help'" not in result.output
    assert "before or after commands" not in result.output
    assert not any(char in result.output for char in "╭╰│")
    assert all(len(line) <= width for line in result.output.splitlines())


@pytest.mark.parametrize("command_path", [[], ["craft", "search"], ["store", "sources", "add"]])
@pytest.mark.parametrize("width", [60, 80, 120, 200])
def test_help_adapts_to_terminal_width(command_path: list[str], width: int) -> None:
    cli = typer.main.get_command(app)
    with (
        ClickRunner().isolation(env={"COLUMNS": str(width)}) as streams,
        mock.patch("click.formatting.FORCED_WIDTH", None),
    ):
        assert cli.main([*command_path, "--help"], prog_name="csp", standalone_mode=False) == 0
        output = streams[0].getvalue().decode()

    widest = max(len(line) for line in output.splitlines())
    assert widest <= min(width, 120) - 2
    if width >= 120:
        assert widest > 80


@pytest.mark.parametrize(
    "command_path", [["craft", "search"], ["craft", "create"], ["craft", "show"], ["store", "sources", "add"]]
)
@pytest.mark.parametrize("markup", [None, "rich"])
def test_nested_help_exposes_only_position_independent_globals(command_path: list[str], markup) -> None:
    cli = typer.main.get_command(app)
    command = cli
    for name in command_path:
        assert isinstance(command, TyperGroup)
        with click.Context(command) as ctx:
            command = command.get_command(ctx, name)
    assert isinstance(command, (TyperCommand, TyperGroup))
    command.rich_markup_mode = markup
    result = ClickRunner().invoke(cli, [*command_path, "--help"])

    assert result.exit_code == 0, result.output
    local, global_options = result.output.split("\nGLOBAL OPTIONS\n", 1)
    for name in ("--output", "--workspace", "--debug"):
        assert name in global_options
        assert not re.search(rf"^\s+{name}\b", local, re.MULTILINE)
    assert "--user-uri" not in global_options
    assert "--version" not in global_options


@pytest.mark.parametrize(
    ("command_path", "usage"),
    [
        (["craft", "search"], "csp craft search [OPTIONS] [PATTERN]"),
        (["craft", "create"], "csp craft create [OPTIONS] PATH"),
        (["status"], "csp status [OPTIONS] [COMMAND] [ARGS]..."),
        (["store"], "csp store [OPTIONS] COMMAND [ARGS]..."),
    ],
)
def test_help_usage_matches_available_commands(command_path: list[str], usage: str) -> None:
    result = runner.invoke(app, [*command_path, "--help"])

    assert result.exit_code == 0, result.output
    assert result.output.split("Usage\n", 1)[1].splitlines()[0].strip() == usage


def test_generated_usage_matches_terminal_help() -> None:
    pages = build_cli_reference_pages()

    assert "## `csp telemetry send`" in pages["automation.md"]

    for path in (["craft", "search"], ["craft", "create"], ["status"]):
        result = runner.invoke(app, [*path, "--help"])
        assert result.exit_code == 0, result.output
        usage = result.output.split("Usage\n", 1)[1].splitlines()[0].strip()
        assert f"\n{usage}\n" in pages[f"{path[0]}.md"]
    assert "search.md" not in pages


def test_usage_reports_and_automation_reference_are_discoverable():
    pages = build_cli_reference_pages()
    result = runner.invoke(app, ["usage", "--help"])
    assert result.exit_code == 0, result.output
    assert "COMMANDS" not in result.output
    assert "--limit" in result.output
    assert "csp usage [OPTIONS]" in pages["usage.md"]
    assert "`--limit`" in pages["usage.md"]
    assert "csp usage summary" not in pages["usage.md"]
    assert "csp usage crafts" not in pages["usage.md"]
    assert "## `csp analytics record`" in pages["automation.md"]
    assert "csp analytics sync" not in pages["automation.md"]
    assert "## `csp telemetry send`" in pages["automation.md"]
    assert "[Analytics and telemetry hooks](automation.md)" in pages["telemetry.md"]
    for command in ("status", "enable", "disable", "preview"):
        assert f"## `csp telemetry {command}`" in pages["telemetry.md"]


@pytest.mark.parametrize(
    ("command", "suggestions"),
    [
        (["session"], ["sessions"]),
        (["craft", "sho"], ["show"]),
        (["stor"], ["store"]),
        (["qzxv"], []),
    ],
)
def test_unknown_command_suggests_matches_once(command: list[str], suggestions: list[str]) -> None:
    result = runner.invoke(app, command)

    assert result.exit_code == 2
    assert f"No such command '{command[-1]}'." in result.output
    assert result.output.count("Did you mean") == bool(suggestions)
    for suggestion in suggestions:
        assert result.output.count(f"'{suggestion}'") == 1


@pytest.mark.parametrize("command", [[], ["fetch", "csp+https://github.com/alice/crafts"], ["publish"], ["update"]])
def test_profile_command_is_unavailable(command: list[str]) -> None:
    result = runner.invoke(app, ["profile", *command])
    assert result.exit_code == 2
    assert "No such command 'profile'" in result.output


@pytest.mark.parametrize(
    "command_path",
    [
        ["validate"],
        ["store"],
        ["init"],
        ["init", "workspace"],
        ["init", "plugin"],
        ["craft", "show"],
    ],
    ids=[
        "validate",
        "stores",
        "init",
        "init-workspace",
        "init-plugin",
        "crafts-show",
    ],
)
def test_subcommand_help_exits_zero(command_path: list[str]) -> None:
    result = runner.invoke(app, [*command_path, "--help"])
    assert result.exit_code == 0


@pytest.mark.parametrize(
    "command",
    [
        ["discover"],
        ["pull"],
        ["subscribe"],
        ["unsubscribe"],
        ["catalog", "build"],
        ["invitations"],
        ["accept-invitation", "42"],
        ["inspect", "csp+https://github.com/alice/store"],
        ["namespace"],
    ],
)
def test_retired_store_operations_are_unavailable(command: list[str]) -> None:
    result = runner.invoke(app, ["store", *command])
    assert result.exit_code == 2
    assert f"No such command '{command[0]}'" in result.output


def test_search_help() -> None:
    result = runner.invoke(app, ["craft", "search", "--help"])
    assert result.exit_code == 0
    assert "--store" in result.output
    for removed in ("--files-only", "--scope", "--target", "--next"):
        assert removed not in result.output


@pytest.mark.parametrize("arguments", [[], ["retry"], ["--help"]])
def test_top_level_search_is_unavailable(arguments: list[str]) -> None:
    result = runner.invoke(app, ["search", *arguments])

    assert result.exit_code == 2
    assert "No such command 'search'." in result.output


# ---------------------------------------------------------------------------
# --channel: release/canary/dev, derived from CLAUDE_PLUGIN_ROOT
# ---------------------------------------------------------------------------


def test_channel_release(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "csp" / "0.12.0"
    root.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))

    result = runner.invoke(app, ["--channel"])

    assert result.exit_code == 0
    assert result.output.strip() == "release"


def test_channel_canary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "csp-canary" / "0.12.0"
    root.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))

    result = runner.invoke(app, ["--channel"])

    assert result.exit_code == 0
    assert result.output.strip() == "canary"


def test_channel_dev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "csp-dev" / "0.12.0"
    root.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))

    result = runner.invoke(app, ["--channel"])

    assert result.exit_code == 0
    assert result.output.strip() == "dev"


def test_channel_falls_back_to_source_tree_walk_when_unset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No `CLAUDE_PLUGIN_ROOT` hint and no marketplace-installed registry
    (isolated `Path.home()`) -- resolves via the source-tree walk onto this
    repo's own `implementations/plugins/csp`, which is a `dev` checkout."""
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    result = runner.invoke(app, ["--channel"])

    assert result.exit_code == 0
    assert result.output.strip() == "dev"


# ---------------------------------------------------------------------------
# status latest-release
# ---------------------------------------------------------------------------


def test_status_latest_release_reports_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tmp_csp_home: Path
) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["v0.6.0"]
    )
    root = tmp_path / "csp" / "0.5.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"version": "0.5.0", "repository": "https://github.com/craftsharingprotocol/craftsharingprotocol"})
    )
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))

    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "--output", "json", "status", "latest-release"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["checked"] is True
    assert payload["update_available"] is True
    assert payload["latest_version"] == "0.6.0"


def test_status_latest_release_skips_off_release_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tmp_csp_home: Path
) -> None:
    root = tmp_path / "csp-canary" / "0.5.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "0.5.0"}))
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))

    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "--output", "json", "status", "latest-release"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["checked"] is False
    assert payload["channel"] == "canary"


def test_config_set_rejects_unsupported_discovery_setting(tmp_csp_home: Path) -> None:
    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "config", "set", "discover.min_score", "1.5"])

    assert result.exit_code == 2
    assert "unsupported config key" in result.output


@pytest.mark.parametrize("command", ["preflight", "finalize"])
def test_legacy_initialization_commands_are_unavailable(command: str) -> None:
    result = runner.invoke(app, ["init", command])
    assert result.exit_code == 2
    assert f"No such command '{command}'" in result.output


def test_config_whoami_help() -> None:
    result = runner.invoke(app, ["config", "whoami", "--help"])
    assert result.exit_code == 0
    assert "--host" in result.output


def test_config_set_persists_declared_feature(tmp_csp_home: Path) -> None:
    from csp.workspace.providers.config_fs import CspConfigFileSystemProvider

    result = runner.invoke(
        app,
        ["--workspace", str(tmp_csp_home), "config", "set", "plugin.craft_hint.enabled", "false"],
    )

    assert result.exit_code == 0, result.output
    assert "Set plugin.craft_hint.enabled = False" in result.output
    assert CspConfigFileSystemProvider(tmp_csp_home / "vault" / "config").load().plugin.craft_hint.enabled is False


def test_config_set_rejects_unknown_key(tmp_csp_home: Path) -> None:
    result = runner.invoke(
        app,
        ["--workspace", str(tmp_csp_home), "config", "set", "plugin.unknown.enabled", "true"],
    )

    assert result.exit_code == 2
    assert "unsupported config key" in result.output


def test_config_get_telemetry_fails_closed_on_malformed_config(tmp_csp_home: Path) -> None:
    (tmp_csp_home / "config.yml").write_text("plugin: [invalid")

    result = runner.invoke(
        app,
        ["--workspace", str(tmp_csp_home), "--output", "plain", "config", "get", "telemetry.enabled"],
    )

    # stdout, not output: a malformed config also emits a stderr warning, and
    # `result.output` is the two streams combined. The invariant under test is
    # what a caller reads from stdout.
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "False"


def test_config_get_telemetry_disabled_without_config(tmp_csp_home: Path) -> None:
    """Before config.yml exists (e.g. before csp init has ever run), telemetry must
    read as disabled -- there's been no opportunity to see the opt-out. This is what
    the plugin hooks' telemetry_enabled() reads via `csp config get`, so it has to
    agree with the CLI-side default in csp.workspace.analytics_enablement.telemetry_enabled."""
    result = runner.invoke(
        app,
        ["--workspace", str(tmp_csp_home), "--output", "plain", "config", "get", "telemetry.enabled"],
    )

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "False"


# ---------------------------------------------------------------------------
# config whoami: functional output
# ---------------------------------------------------------------------------


def test_config_whoami_host_json() -> None:
    from csp_sdk.model import UserUri

    from csp.workspace.identity import Identity

    with mock.patch.object(Identity, "resolve", return_value=UserUri("github.com/alice")):
        result = runner.invoke(app, ["--output", "json", "config", "whoami", "--host", "github.com"])
    assert result.exit_code == 0
    assert '"user_id":"github.com/alice"' in result.output.replace(" ", "")
    assert '"host":"github.com"' in result.output.replace(" ", "")


@pytest.mark.parametrize("flag", [None, "example.com/bob"])
def test_user_uri_override_selects_identity_with_flag_precedence(tmp_csp_home: Path, monkeypatch, flag) -> None:
    monkeypatch.setenv("CSP_USER_URI", "example.com/alice")
    result = runner.invoke(
        app,
        [
            "--workspace",
            str(tmp_csp_home),
            "--output",
            "json",
            *(["--user-uri", flag] if flag else []),
            "config",
            "whoami",
            "--host",
            "example.com",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["user_id"] == (flag or "example.com/alice")


def test_config_whoami_default_lists_configured_identities(monkeypatch: pytest.MonkeyPatch, tmp_csp_home: Path) -> None:
    from csp.workspace import CspConfig
    from csp.workspace.providers.config_fs import CspConfigFileSystemProvider

    monkeypatch.delenv("CSP_USER_URI", raising=False)
    monkeypatch.setattr(GitHubHostProvider, "current_user", lambda self, *, host=None: None)
    monkeypatch.setattr(GitHubHostProvider, "configured_hosts", lambda self: [])
    CspConfigFileSystemProvider(tmp_csp_home / "vault" / "config").save(
        CspConfig(
            user_ids={
                "github.com": "github.com/alice",
                "ghe.example.com": "ghe.example.com/alice-work",
            }
        )
    )
    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "config", "whoami"])
    assert result.exit_code == 0
    assert "not added" not in result.output
    assert "github.com: github.com/alice" in result.output
    assert "ghe.example.com: ghe.example.com/alice-work" in result.output


def test_config_whoami_default_merges_auto_resolved_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_csp_home: Path
) -> None:
    """A host with no pinned entry still shows up, via the same fallback a bare resolve() uses."""
    monkeypatch.delenv("CSP_USER_URI", raising=False)
    monkeypatch.setattr(GitHubHostProvider, "current_user", lambda self, *, host=None: "alice")
    monkeypatch.setattr(GitHubHostProvider, "configured_hosts", lambda self: [])
    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "config", "whoami"])
    assert result.exit_code == 0
    assert "github.com: github.com/alice" in result.output


def test_config_whoami_default_flags_gh_hosts_not_yet_added(
    monkeypatch: pytest.MonkeyPatch, tmp_csp_home: Path
) -> None:
    """A host gh is authenticated against, but CSP hasn't recorded, shows up as a helper hint."""
    monkeypatch.delenv("CSP_USER_URI", raising=False)
    monkeypatch.setattr(GitHubHostProvider, "configured_hosts", lambda self: ["github.com", "ghe.example.com"])
    monkeypatch.setattr(
        GitHubHostProvider,
        "current_user",
        lambda self, *, host=None: {"github.com": "alice", "ghe.example.com": "alice-work"}.get(host),
    )
    # The default host (github.com, since no owned store) resolves normally; ghe.example.com
    # is only known to gh, not to CSP, so it should surface as an "available" hint, not a listed identity.
    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "config", "whoami"])
    assert result.exit_code == 0
    assert "github.com: github.com/alice" in result.output
    assert (
        "ghe.example.com: ghe.example.com/alice-work  "
        "(not added -- run `csp config set-user-id ghe.example.com/alice-work`)"
    ) in result.output
    # Configured identities come before the not-yet-added ones.
    configured_idx = result.output.index("github.com: github.com/alice")
    available_idx = result.output.index("ghe.example.com")
    assert configured_idx < available_idx


def test_config_whoami_default_json() -> None:
    from csp_sdk.model import UserUri

    from csp.workspace.identity import Identity

    with (
        mock.patch.object(Identity, "all", return_value={"github.com": UserUri("github.com/alice")}),
        mock.patch.object(Identity, "discoverable", return_value={}),
    ):
        result = runner.invoke(app, ["--output", "json", "config", "whoami"])
    assert result.exit_code == 0
    assert '"identities":{"github.com":"github.com/alice"}' in result.output.replace(" ", "").replace("\n", "")
    assert '"available":{}' in result.output.replace(" ", "").replace("\n", "")


def test_config_whoami_default_empty_message(monkeypatch: pytest.MonkeyPatch, tmp_csp_home: Path) -> None:
    monkeypatch.delenv("CSP_USER_URI", raising=False)
    monkeypatch.setattr(GitHubHostProvider, "current_user", lambda self, *, host=None: None)
    monkeypatch.setattr(GitHubHostProvider, "configured_hosts", lambda self: [])
    result = runner.invoke(app, ["--workspace", str(tmp_csp_home), "config", "whoami"])
    assert result.exit_code == 0
    assert "No identities found" in result.output


def test_config_whoami_unresolvable_exits_1() -> None:
    from csp_sdk.errors import UnauthenticatedError

    from csp.workspace.identity import Identity

    with mock.patch.object(Identity, "resolve", side_effect=UnauthenticatedError("set CSP_USER_URI")):
        result = runner.invoke(app, ["config", "whoami", "--host", "github.com"])
    assert result.exit_code == 1


@pytest.mark.parametrize("host", [None, "example.test"])
@pytest.mark.parametrize("output", ["json", "plain"])
def test_config_whoami_keeps_sdk_error_details_for_required_and_list_lookups(host, output) -> None:
    from csp_sdk.errors import BackendDetail, UnavailableError, describe, document

    from csp.workspace.identity import Identity

    error = UnavailableError(
        "account lookup unavailable", retry_after=30, backend=BackendDetail(namespace="github", reason="rate_limited")
    )
    operation = "resolve" if host else "all"
    args = ["--output", output, "config", "whoami"]
    if host:
        args += ["--host", host]
    with mock.patch.object(Identity, operation, side_effect=error):
        result = runner.invoke(app, args)
    assert result.exit_code == 1
    if output == "json":
        assert result.stderr == ""
        assert json.loads(result.stdout) == {"error": document(error)}
    else:
        assert result.stdout == ""
        assert result.stderr == f"ERROR: {describe(error)}\n"


@pytest.mark.parametrize("failure", ["authentication", "network", "missing_executable"])
def test_installed_whoami_preserves_the_account_lookup_failure(tmp_path, failure) -> None:
    import os
    import subprocess
    import sys

    commands = tmp_path / "bin"
    commands.mkdir()
    if failure != "missing_executable":
        gh = commands / "gh"
        status = 4 if failure == "authentication" else 1
        gh.write_text(f"#!/bin/sh\nprintf '%s\\n' 'account lookup failed' >&2\nexit {status}\n")
        gh.chmod(0o700)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from csp.cli import run; run()",
            "--workspace",
            str(tmp_path / "workspace"),
            "--output",
            "json",
            "config",
            "whoami",
            "--host",
            "example.test",
        ],
        env={**os.environ, "PATH": str(commands)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1, result.stderr
    assert result.stderr == ""
    error = json.loads(result.stdout)["error"]
    if failure == "missing_executable":
        assert isinstance(error, str)
        assert "gh" in error
    else:
        assert error["code"] == ("Unauthenticated" if failure == "authentication" else "Unavailable")
        assert error["action"] == ("reauthenticate" if failure == "authentication" else "retry_later")


def test_config_whoami_unresolvable_prints_clean_error(monkeypatch: pytest.MonkeyPatch, tmp_csp_home: Path) -> None:
    """Identity lookup failures produce an actionable CLI error without a traceback."""
    monkeypatch.delenv("CSP_USER_URI", raising=False)
    monkeypatch.setattr(GitHubHostProvider, "current_user", lambda self, *, host=None: None)

    result = runner.invoke(
        app,
        ["--workspace", str(tmp_csp_home), "config", "whoami", "--host", "bogus.example.com"],
    )

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "ERROR: Unauthenticated: Could not resolve your CSP user id on bogus.example.com" in result.output


# ---------------------------------------------------------------------------
# validate: valid fixture exits 0, invalid exits 1
# ---------------------------------------------------------------------------

FIXTURES_DIR = __import__("pathlib").Path(__file__).parents[1] / "fixtures"


# ---------------------------------------------------------------------------
# safe_write_text
# ---------------------------------------------------------------------------


def test_safe_write_text_writes_content(tmp_path: Path) -> None:
    target = tmp_path / "out.yml"
    safe_write_text(target, "hello: world\n")
    assert target.read_text() == "hello: world\n"


def test_safe_write_text_overwrites_existing(tmp_path: Path) -> None:
    target = tmp_path / "out.yml"
    target.write_text("old content\n")
    safe_write_text(target, "new content\n")
    assert target.read_text() == "new content\n"


def test_safe_write_text_no_temp_file_left_on_success(tmp_path: Path) -> None:
    target = tmp_path / "out.yml"
    safe_write_text(target, "data\n")
    tmp_files = [p for p in tmp_path.iterdir() if p.name != target.name]
    assert tmp_files == [], f"unexpected temp files: {tmp_files}"


def test_safe_write_text_cleans_up_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "out.yml"
    with mock.patch("os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError, match="disk full"):
            safe_write_text(target, "data\n")
    tmp_files = [p for p in tmp_path.iterdir()]
    assert tmp_files == [], f"temp file not cleaned up: {tmp_files}"


def test_safe_write_text_original_unchanged_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "out.yml"
    target.write_text("original\n")
    with mock.patch("os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            safe_write_text(target, "new\n")
    assert target.read_text() == "original\n"


# ---------------------------------------------------------------------------
# Craft staging APIs
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# csp extract --from
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# validate_craft_folder
# ---------------------------------------------------------------------------


def _make_craft_folder(tmp_path: Path, name: str = "my-craft") -> Path:
    """Write a complete valid craft folder under tmp_path."""
    from tests.craft_helpers import write_craft

    folder = tmp_path / name
    write_craft(folder, name=name)
    return folder


# ---------------------------------------------------------------------------
# csp craft clean
# ---------------------------------------------------------------------------


CLEAN_URI = "csp+https://github.com/alice/drafts#craft_4z3gq4mysx9j79mr9dby5grfgq"


def test_clean_cmd_requires_destination_store(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--workspace", str(tmp_path / ".csp"), "craft", "clean", CLEAN_URI])

    assert result.exit_code == 2
    assert "--store" in result.output


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (ValueError("store unavailable"), "store unavailable"),
        (InvalidDataError("store", "invalid store metadata"), "invalid store metadata"),
    ],
)
def test_clean_cmd_rejects_destination_before_agent(tmp_path: Path, error: Exception, message: str) -> None:
    from unittest.mock import patch

    with (
        patch("csp.workflow.clean._resolve_destinations", side_effect=error),
        patch("csp.workflow.clean.run_clean_agent", side_effect=AssertionError("agent must not run")),
    ):
        result = runner.invoke(
            app, ["--workspace", str(tmp_path / ".csp"), "craft", "clean", CLEAN_URI, "--store", "alice/work"]
        )

    assert result.exit_code == 1
    assert message in result.output


def test_sanitize_command_is_not_available() -> None:
    result = runner.invoke(app, ["craft", "sanitize", "--help"])
    assert result.exit_code == 2
    assert "No such command 'sanitize'" in result.output


# ---------------------------------------------------------------------------
# csp audit
# ---------------------------------------------------------------------------


def _audit_agent_result(*, cleared: bool = True, error: str | None = None):  # noqa: ANN202
    from csp.workflow.security_auditor import AuditAgentResponse

    return AuditAgentResponse(cleared=cleared, error=error)


def test_audit_cmd_records_verdict_in_craft_state(tmp_path: Path) -> None:
    from unittest.mock import patch

    import yaml

    home = tmp_path / ".csp"
    staging = tmp_path / "staging"
    staging.mkdir()
    folder = _make_craft_folder(staging)
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: _audit_agent_result(),
    ):
        result = runner.invoke(app, ["--workspace", str(home), "craft", "audit", str(folder)])
    assert result.exit_code == 0
    assert re.fullmatch(
        r"audit recorded: cleared=true revision=sha256:[0-9a-f]{64}\n"
        r"audited for no destination: clean the craft for a store before publishing it there\n",
        result.output,
    )

    from tests.craft_helpers import CRAFT_ID

    verdicts = list(
        (home / "vault" / "data" / "craft-state" / CRAFT_ID / "audits" / "publication").glob("*.audit.yaml")
    )
    assert len(verdicts) == 1
    record = yaml.safe_load(verdicts[0].read_text())
    assert [(item["auditor"], item["cleared"], item["findings"]) for item in record["auditors"]] == [
        ("security", True, [])
    ]
    from csp.workspace.providers.craft_submission_fs import read_revision

    assert read_revision(folder).metadata.id == CRAFT_ID


def test_audit_cmd_writes_nothing_into_the_craft_folder(tmp_path: Path) -> None:
    from unittest.mock import patch

    folder = _make_craft_folder(tmp_path)
    before = sorted(path.relative_to(folder) for path in folder.rglob("*"))
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: _audit_agent_result(),
    ):
        runner.invoke(app, ["craft", "audit", str(folder)])
    assert sorted(path.relative_to(folder) for path in folder.rglob("*")) == before


def test_audit_cmd_agent_error_reply_is_infrastructure_failure(tmp_path: Path) -> None:
    from unittest.mock import patch

    folder = _make_craft_folder(tmp_path)
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: _audit_agent_result(cleared=False, error="model unavailable"),
    ):
        result = runner.invoke(app, ["craft", "audit", str(folder), "--output", "json"])
    assert result.exit_code == 1
    assert "audit agent infrastructure failure: model unavailable" in result.output
    assert '"cleared"' not in result.output


def test_audit_cmd_no_cleared_exits_1(tmp_path: Path) -> None:
    from unittest.mock import patch

    folder = _make_craft_folder(tmp_path)
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: _audit_agent_result(cleared=False),
    ):
        result = runner.invoke(app, ["craft", "audit", str(folder)])
    assert result.exit_code == 1
    assert re.fullmatch(
        r"audit recorded: cleared=false revision=sha256:[0-9a-f]{64}\n"
        r"audited for no destination: clean the craft for a store before publishing it there\n",
        result.output,
    )


def test_audit_cmd_blocked_json_is_structured(tmp_path: Path) -> None:
    from unittest.mock import patch

    folder = _make_craft_folder(tmp_path)
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: _audit_agent_result(cleared=False),
    ):
        result = runner.invoke(app, ["craft", "audit", str(folder), "--output", "json"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["success"] is True
    assert payload["cleared"] is False


def test_audit_cmd_agent_error_is_not_a_blocked_verdict(tmp_path: Path) -> None:
    from unittest.mock import patch

    folder = _make_craft_folder(tmp_path)
    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=RuntimeError("EPERM creating session-env"),
    ):
        result = runner.invoke(app, ["craft", "audit", str(folder)])
    assert result.exit_code == 1
    assert "EPERM creating session-env" in result.output
    assert '"cleared"' not in result.output


def test_audit_cmd_missing_folder_exits_1(tmp_path: Path) -> None:
    result = runner.invoke(app, ["craft", "audit", str(tmp_path / "nonexistent")])
    assert result.exit_code == 1
    assert "craft path must be a real directory" in result.output
    assert "craft path must be a real directory" in result.output


def test_audit_cmd_missing_path_exits_2(tmp_path: Path) -> None:
    result = runner.invoke(app, ["craft", "audit"])
    assert result.exit_code == 2


# ---------------------------------------------------------------------------
# csp audit command
# ---------------------------------------------------------------------------


def test_audit_hidden_subcommands_are_not_public() -> None:
    result = runner.invoke(app, ["craft", "audit", "run"])
    assert result.exit_code == 1
    assert "craft path must be a real directory" in result.output


# ---------------------------------------------------------------------------
# csp craft
# ---------------------------------------------------------------------------


def test_crafts_show_help() -> None:
    result = runner.invoke(app, ["craft", "show", "--help"])
    assert result.exit_code == 0
    assert "--file" in result.output
    for removed in ("--status", "--store", "--host", "--next", "--path"):
        assert removed not in result.output


def test_config_rejects_removed_lifecycle_hooks_command() -> None:
    result = runner.invoke(app, ["config", "hooks", "list"])
    assert result.exit_code == 2
    assert "No such command" in result.output


def test_retired_profile_validation_kind_is_rejected(tmp_path: Path) -> None:
    archived = tmp_path / "PROFILE.md"
    archived.write_text("---\nname: legacy\n---\n")
    explicit = runner.invoke(app, ["validate", "--kind", "profile", str(archived)])
    detected = runner.invoke(app, ["validate", str(archived)])
    assert explicit.exit_code != 0
    assert detected.exit_code != 0
    assert archived.read_text() == "---\nname: legacy\n---\n"


def test_profile_history_bootstrap_is_unavailable() -> None:
    result = runner.invoke(app, ["init", "bootstrap"])
    assert result.exit_code == 2
    assert "No such command 'bootstrap'" in result.output


@pytest.mark.parametrize(
    "value",
    [
        "",
        "alice",
        "gh:alice",
        "github:alice",
        "https://github.com/alice",
        "gh+https://ghe.example.com/alice",
        "github.com/alice\n",
    ],
)
@pytest.mark.parametrize("boundary", ["flag", "environment", "set-user-id"])
def test_noncanonical_user_identity_is_an_actionable_usage_error(tmp_csp_home, monkeypatch, value, boundary) -> None:
    monkeypatch.delenv("CSP_USER_URI", raising=False)
    args = ["--workspace", str(tmp_csp_home)]
    if boundary == "environment":
        monkeypatch.setenv("CSP_USER_URI", value)
    if boundary == "flag":
        args += ["--user-uri", value]
    args += ["config", "set-user-id", value] if boundary == "set-user-id" else ["config", "whoami"]
    result = runner.invoke(app, args)
    assert result.exit_code == 2, (result.output, result.exception)
    assert "invalid" in result.output.lower()
    assert "UserUri" in result.output
    assert not (tmp_csp_home / "config.yml").exists()
