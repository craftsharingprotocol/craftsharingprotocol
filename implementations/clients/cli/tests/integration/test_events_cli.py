"""CLI-side event plumbing: command paths, the egress gate, surfaces, and cli.run()."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import click
import pytest
from typer.main import get_command

from csp import cli as cli_module
from csp.cli import app
from csp.ops.analytics.command_path import resolve_command_path
from csp.ops.analytics.reject import OPERATION_EXCLUSIONS
from csp.providers.posthog import build_batch_payload
from csp.telemetry_sender import start_telemetry_sender
from csp.workspace import CspConfig
from csp.workspace.analytics_enablement import telemetry_enabled
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
from csp.workspace.workspace import Workspace
from tests.config_helpers import write_config

ANALYTICS_ID = "analytics_0123456789abcdef0123456789abcdef"


# -- command paths -----------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--workspace", "/private/workspace", "craft", "search"], "craft search"),
        (["config", "get", "csp.version"], "config get"),
        (["store", "sources", "add", "csp+https://github.com/private/repository"], "store sources add"),
        (["--version"], "version"),
        (["--version", "--verbose"], "version"),
        (["--channel"], "channel"),
        (["--help"], "help"),
        (["not-a-command", "private-value"], "unknown"),
        (["crafts", "--version"], "unknown"),
        (["stores", "list"], "unknown"),
    ],
)
def test_resolve_command_path_discards_arguments(args: list[str], expected: str) -> None:
    assert resolve_command_path(app, args) == expected


def _command_paths() -> list[str]:
    root = get_command(app)
    paths: list[str] = []

    def walk(command: click.Command, prefix: tuple[str, ...]) -> None:
        if prefix:
            paths.append(" ".join(prefix))
        if isinstance(command, click.Group):
            with click.Context(command) as ctx:
                for name in sorted(command.list_commands(ctx)):
                    child = command.get_command(ctx, name)
                    assert child is not None
                    walk(child, (*prefix, name))

    assert isinstance(root, click.Group)
    walk(root, ())
    return paths


def test_every_registered_command_resolves_to_its_own_path() -> None:
    """A command that resolved to "unknown" would be recorded under a name nobody can query."""
    paths = _command_paths()

    assert len(paths) > 20
    unresolved = [p for p in paths if resolve_command_path(app, p.split()) != p]
    assert unresolved == []


def test_every_excluded_operation_is_a_registered_command() -> None:
    assert OPERATION_EXCLUSIONS.keys() <= set(_command_paths())


@pytest.mark.parametrize("command", OPERATION_EXCLUSIONS)
@pytest.mark.parametrize("child_session", [False, True])
def test_integration_polling_skips_recording_and_delivery(command, child_session, monkeypatch):
    if child_session:
        monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    else:
        monkeypatch.delenv("CLAUDE_CODE_CHILD_SESSION", raising=False)

    def fail(**kwargs):
        raise AssertionError("Excluded polling must not open the workspace or inspect the queue")

    monkeypatch.setattr("csp.workspace.Workspace", fail)
    cli_module._record_invocation(command, success=True)


def test_installed_entry_point_is_the_recording_wrapper() -> None:
    pyproject = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["scripts"]["csp"] == "csp.cli:run"


# -- batch framing -----------------------------------------------------------


def test_build_batch_payload_wraps_events() -> None:
    event = {"event": "csp.operation.completed", "distinct_id": ANALYTICS_ID, "properties": {}}

    payload = build_batch_payload([event])

    assert payload["api_key"].startswith("phc_")
    assert payload["batch"] == [event]


def test_start_telemetry_sender_starts_detached_sender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict]] = []

    class FakeProcess:
        def __init__(self) -> None:
            self.stdin = None

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    start_telemetry_sender(tmp_path)

    args, kwargs = calls[0]
    assert args == [sys.executable, "-m", "csp.telemetry_sender", str(tmp_path)]
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["start_new_session"] is True


# -- the egress gate ---------------------------------------------------------


def test_telemetry_enabled_respects_env_over_config(tmp_path: Path) -> None:
    CspConfigFileSystemProvider(tmp_path / "vault" / "config").save(CspConfig(telemetry={"enabled": False}))

    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {}) is False
    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {"CSP_TELEMETRY": "1"}) is True
    assert (
        telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {"CSP_TELEMETRY": "0"}) is False
    )
    # An empty-but-set CSP_TELEMETRY must defer to config, not read as "enabled".
    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {"CSP_TELEMETRY": ""}) is False


def test_telemetry_enabled_disabled_without_config(tmp_path: Path) -> None:
    """No config.yml at all -- e.g. before csp init has ever run -- must not
    default to enabled; there's been no opportunity to see the opt-out."""
    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {}) is False


def test_telemetry_enabled_fails_closed_on_unrecognized_env_value(tmp_path: Path) -> None:
    CspConfigFileSystemProvider(tmp_path / "vault" / "config").save(CspConfig(telemetry={"enabled": True, "notice": 1}))

    assert (
        telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {"CSP_TELEMETRY": "nah"}) is False
    )


def test_invalid_config_fails_closed(tmp_path: Path) -> None:
    write_config(tmp_path, "config.yml", "plugin: [invalid")

    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {}) is False


def test_flat_bool_feature_key_revokes_explicit_consent(tmp_path: Path) -> None:
    """A flat `plugin.craft_hint: true` fails validation, so this gate
    closes even though the opt-in is readable in the same file. Events.record
    consults this at record time, so an affected install queues nothing and
    cannot report that it is stuck. A follow-up may read the consent key
    leniently, and this assertion should change with it."""
    write_config(tmp_path, "config.yml", "plugin:\n  craft_hint: true\ntelemetry:\n  enabled: true\n  notice: 1\n")

    assert telemetry_enabled(CspConfigFileSystemProvider(tmp_path / "vault" / "config"), {}) is False


def test_telemetry_enabled_fails_closed_on_permission_error(tmp_path: Path) -> None:
    """provider.exists() itself can raise (e.g. a permission-denied workspace
    directory), not just provider.load() -- both must resolve to disabled rather
    than letting the exception escape telemetry_enabled's declared bool return."""
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "config.yml").write_text("telemetry:\n  enabled: false\n")
    os.chmod(locked, 0o000)
    try:
        assert telemetry_enabled(CspConfigFileSystemProvider(locked / "vault" / "config"), {}) is False
    finally:
        os.chmod(locked, 0o700)


def _capture_run(monkeypatch: pytest.MonkeyPatch, app_body, command: str) -> list[dict]:
    recorded: list[dict] = []
    monkeypatch.setattr(cli_module, "app", app_body)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda app, args: command)
    monkeypatch.setattr(
        "csp.workspace.events.Events.record",
        lambda self, kind, **props: recorded.append({"kind": kind, **props}),
    )
    return recorded


@pytest.mark.parametrize("child_session", [False, True])
def test_run_records_a_successful_invocation(monkeypatch: pytest.MonkeyPatch, child_session: bool) -> None:
    if child_session:
        monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    else:
        monkeypatch.delenv("CLAUDE_CODE_CHILD_SESSION", raising=False)

    def succeed() -> None:
        raise SystemExit(0)

    recorded = _capture_run(monkeypatch, succeed, "status")

    with pytest.raises(SystemExit, match="0"):
        cli_module.run()

    assert recorded[0]["kind"] == "csp.operation.completed"
    assert recorded[0]["attributes"].operation_name == "status"
    assert recorded[0]["attributes"].operation_success is True


def test_run_treats_bare_sys_exit_as_success(monkeypatch: pytest.MonkeyPatch) -> None:
    def bare_exit() -> None:
        raise SystemExit

    recorded = _capture_run(monkeypatch, bare_exit, "status")

    with pytest.raises(SystemExit):
        cli_module.run()

    assert recorded[0]["attributes"].operation_success is True


def test_run_records_a_failed_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise SystemExit(2)

    recorded = _capture_run(monkeypatch, fail, "validate")

    with pytest.raises(SystemExit, match="2"):
        cli_module.run()

    assert recorded[0]["attributes"].operation_name == "validate"
    assert recorded[0]["attributes"].operation_success is False


def test_run_survives_resolve_command_path_crashing(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[bool] = []

    def broken_resolve(app, args):
        raise RuntimeError("boom")

    def succeed() -> None:
        ran.append(True)
        raise SystemExit(0)

    recorded: list[dict] = []
    monkeypatch.setattr(cli_module, "app", succeed)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", broken_resolve)
    monkeypatch.setattr(
        "csp.workspace.events.Events.record",
        lambda self, kind, **props: recorded.append({"kind": kind, **props}),
    )

    with pytest.raises(SystemExit, match="0"):
        cli_module.run()

    assert ran == [True]
    assert recorded[0]["attributes"].operation_name == "unknown"


def test_run_schedules_throttled_background_delivery_without_network(monkeypatch, tmp_path):
    spawned: list[object] = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a) or None)

    def fail(*args, **kwargs):
        raise AssertionError("An invocation must leave HTTP delivery to the worker")

    monkeypatch.setattr("csp.providers.posthog.send_posthog", fail)
    monkeypatch.setattr(cli_module, "WORKSPACE", tmp_path / "csp")
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    (tmp_path / "csp").mkdir()
    write_config(tmp_path / "csp", "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n", encoding="utf-8")

    def succeed() -> None:
        raise SystemExit(0)

    monkeypatch.setattr(cli_module, "app", succeed)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda app, args: "craft show")

    with pytest.raises(SystemExit, match="0"):
        cli_module.run()
    with pytest.raises(SystemExit, match="0"):
        cli_module.run()
    assert len(spawned) == 1
    assert spawned[0][0][-3:] == ["-m", "csp.telemetry_sender", str(tmp_path / "csp")]
    records = list(
        AnalyticsEventsFileSystemProvider(
            Workspace(root=tmp_path / "csp").analytics_dir, "csp.operation.completed"
        ).load()
    )
    assert [r.attributes.operation_name for r in records] == ["craft show", "craft show"]


def test_run_records_nothing_for_a_rejected_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli_module, "WORKSPACE", tmp_path / "csp")
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    (tmp_path / "csp").mkdir()
    write_config(tmp_path / "csp", "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n", encoding="utf-8")

    def succeed() -> None:
        raise SystemExit(0)

    monkeypatch.setattr(cli_module, "app", succeed)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda app, args: "config get")

    with pytest.raises(SystemExit, match="0"):
        cli_module.run()

    assert not (tmp_path / "csp" / ".cache" / "analytics").exists()


@pytest.mark.parametrize("path", _command_paths())
def test_help_never_records_an_operation_or_opens_workspace(
    path: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Real help exits before command validation, workspace access, or analytics."""
    root = tmp_path / "csp"
    root.mkdir()
    write_config(root, "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n", encoding="utf-8")
    monkeypatch.setattr(cli_module, "WORKSPACE", root)
    monkeypatch.setenv("CSP_TELEMETRY", "1")
    monkeypatch.setattr(sys, "argv", ["csp", *path.split(), "--help"])

    with pytest.raises(SystemExit) as exit_info:
        cli_module.run()

    assert exit_info.value.code in (0, None)
    records = AnalyticsEventsFileSystemProvider(Workspace(root=root).analytics_dir, "csp.operation.completed").load()
    reported = [r.attributes.operation_name for r in records]
    assert reported == []
    assert sorted(p.name for p in root.iterdir()) == ["vault"]


def test_run_survives_an_unwritable_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Recording must never change the exit code of the command that triggered it."""
    locked = tmp_path / "locked"
    locked.mkdir()
    os.chmod(locked, 0o000)
    monkeypatch.setattr(cli_module, "WORKSPACE", locked / "csp")
    monkeypatch.setenv("CSP_TELEMETRY", "1")

    def succeed() -> None:
        raise SystemExit(0)

    monkeypatch.setattr(cli_module, "app", succeed)
    monkeypatch.setattr("csp.ops.analytics.command_path.resolve_command_path", lambda app, args: "status")

    try:
        with pytest.raises(SystemExit, match="0"):
            cli_module.run()
    finally:
        os.chmod(locked, 0o700)


def test_no_event_payload_carries_argument_values() -> None:
    """The privacy boundary, asserted on the resolved path rather than the event.

    resolve_command_path is what guarantees it: a workspace path and a repo name
    passed as arguments must not survive into the recorded command.
    """
    resolved = resolve_command_path(
        app, ["--workspace", "/private/workspace", "store", "subscribe", "csp+https://github.com/priv/repo"]
    )
    encoded = json.dumps({"command": resolved})
    assert "/private" not in encoded
    assert "repo" not in encoded
