"""Noisy command paths are dropped at collection, before anything is written.

Scoped to command paths, deliberately: agent-driven csp calls are wanted data and
are still recorded, distinguishable through caller attribution.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from csp.cli import app
from csp.formats.events import EventAttributes
from csp.ops.analytics.command_path import resolve_command_path
from csp.ops.analytics.definitions import all_event_definitions, resolve_event_definition
from csp.ops.analytics.reject import OPERATION_EXCLUSIONS, is_rejected
from csp.workspace.events import Events
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider
from csp.workspace.workspace import Workspace
from tests.config_helpers import write_config

CLI_PROPS = EventAttributes(client_name="cli", operation_name="status", operation_success=True)


def _workspace(root: Path) -> Workspace:
    root.mkdir(parents=True, exist_ok=True)
    write_config(root, "config.yml", "telemetry:\n  enabled: true\n  notice: 1\n", encoding="utf-8")
    return Workspace(root=root)


def _events(ws: Workspace, **env: str) -> Events:
    return Events(ws, {"CSP_TELEMETRY": "1", **env})


# -- the list matches what the plugin hooks actually run ----------------------


@pytest.mark.parametrize(
    "argv",
    [
        # session_start.sh, once per session
        ["--output", "json", "config", "get"],
        # the PostToolUse hooks, once per craft load and per skill read
        ["analytics", "record", "csp.skill.read", "--payload", "{}"],
        # the SessionStart and SessionEnd hooks
        ["telemetry", "send"],
    ],
)
def test_every_automated_csp_call_resolves_onto_the_reject_list(argv: list[str]) -> None:
    """These are the exact calls the plugin hooks make.

    Pinning them through resolve_command_path rather than hand-writing the paths
    means a rename that changes a command path fails here instead of silently
    re-admitting the noise.
    """
    assert resolve_command_path(app, argv) in OPERATION_EXCLUSIONS


def test_a_real_user_command_is_not_on_the_list() -> None:
    assert resolve_command_path(app, ["craft", "show", "retry"]) not in OPERATION_EXCLUSIONS
    assert (
        resolve_command_path(app, ["store", "sources", "add", "csp+https://github.com/a/b"]) not in OPERATION_EXCLUSIONS
    )


# -- rejection semantics -----------------------------------------------------


def test_rejected_commands_write_nothing_at_all(tmp_path: Path) -> None:
    """Not gated at egress but dropped at collection: no record, no queue entry, no file."""
    ws = _workspace(tmp_path / "ws")
    events = _events(ws)

    for command in sorted(OPERATION_EXCLUSIONS):
        assert (
            events.record(
                "csp.operation.completed",
                attributes=EventAttributes(
                    operation_name=command, operation_success=True, agent_host_name="claude-code"
                ),
            )
            is None
        )

    assert not ws.analytics_dir.exists(), "a rejected invocation must not even create the directory"


def test_a_non_rejected_command_still_records(tmp_path: Path) -> None:
    ws = _workspace(tmp_path / "ws")
    assert _events(ws).record("csp.operation.completed", attributes=CLI_PROPS) is not None
    assert len(list(AnalyticsEventsFileSystemProvider(ws.analytics_dir, "csp.operation.completed").load())) == 1


def test_agent_driven_invocations_are_recorded(tmp_path: Path) -> None:
    """Rejection is about specific noisy command paths, not about machine calls.

    Agent-driven csp usage is wanted data, and caller attribution is what keeps
    it distinguishable. Only the command path decides whether a record is written.
    """
    ws = _workspace(tmp_path / "ws")
    events = _events(ws)

    assert (
        events.record(
            "csp.operation.completed",
            attributes=EventAttributes(
                operation_name="craft render", operation_success=True, agent_host_name="claude-code"
            ),
        )
        is not None
    )
    assert (
        events.record(
            "csp.operation.completed", attributes=EventAttributes(operation_name="craft render", operation_success=True)
        )
        is not None
    )

    surfaces = [
        r.attributes.agent_host_name
        for r in AnalyticsEventsFileSystemProvider(ws.analytics_dir, "csp.operation.completed").load()
    ]
    assert surfaces == ["claude-code", None]


def test_kinds_without_a_reject_key_are_never_name_rejected() -> None:
    """Only operation has noisy variants; the others must not be filtered by name."""
    for spec in all_event_definitions():
        if spec.reject_on is not None:
            continue
        assert is_rejected(spec, {"topic": "config get"}) is False


def test_reject_key_is_declared_by_the_kind_not_hardcoded() -> None:
    cli = resolve_event_definition("csp.operation.completed")
    assert cli.reject_on == "csp.operation.name"
    assert is_rejected(cli, {"csp.operation.name": "config get"}) is True
    assert is_rejected(cli, {"csp.operation.name": "craft render"}) is False


def test_rejection_happens_after_validation_so_bad_payloads_still_error(tmp_path: Path) -> None:
    """A rejected command must not become a way to smuggle an invalid payload past validation."""
    from pydantic import ValidationError

    ws = _workspace(tmp_path / "ws")
    with pytest.raises(ValidationError):
        _events(ws).record(
            "csp.operation.completed",
            attributes=EventAttributes.model_validate(
                {"csp.operation.name": "config get", "csp.operation.success": True, "argv": "/private/x"}
            ),
        )


def test_queue_stays_empty_when_every_invocation_is_rejected(tmp_path: Path) -> None:
    ws = _workspace(tmp_path / "ws")
    events = _events(ws)
    for command in sorted(OPERATION_EXCLUSIONS):
        events.record(
            "csp.operation.completed",
            attributes=EventAttributes(operation_name=command, operation_success=True, agent_host_name="claude-code"),
        )

    assert list(TelemetryQueueFileSystemProvider(ws.cache).load()) == []
