"""Telemetry consent is chosen against a versioned notice during setup."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.commands import init_cmd
from csp.ops.analytics.notice import NOTICE_VERSION
from csp.workflow.init import run_workspace_init
from csp.workspace import Workspace

runner = CliRunner()


@pytest.fixture
def ws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Workspace:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CSP_WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.delenv("CSP_TELEMETRY", raising=False)
    return Workspace(root=tmp_path / "workspace")


def _saved(ws: Workspace):
    return ws.config_fs_provider().load().telemetry


@pytest.mark.parametrize("choice", [True, False])
def test_init_records_the_choice_against_the_current_notice(ws: Workspace, choice: bool) -> None:
    assert run_workspace_init(ws, telemetry=choice).success
    assert _saved(ws).enabled is choice
    assert _saved(ws).notice == NOTICE_VERSION


def test_init_without_a_choice_turns_telemetry_off_and_records_no_notice(ws: Workspace) -> None:
    assert run_workspace_init(ws).success
    assert _saved(ws).enabled is False
    assert _saved(ws).notice is None


def test_init_without_a_choice_keeps_a_choice_made_against_this_notice(ws: Workspace) -> None:
    run_workspace_init(ws, telemetry=True)
    assert run_workspace_init(ws).success
    assert _saved(ws).enabled is True


def test_init_without_a_choice_turns_off_a_saved_enable_that_never_saw_the_notice(ws: Workspace) -> None:
    run_workspace_init(ws, telemetry=True)
    ws.config_fs_provider().save(
        ws.config_fs_provider().load().model_copy(update={"telemetry": _saved(ws).model_copy(update={"notice": None})})
    )
    assert run_workspace_init(ws).success
    assert _saved(ws).enabled is False


def test_command_flag_sets_the_choice(ws: Workspace) -> None:
    result = runner.invoke(app, ["init", "--output", "json", "workspace", "--no-telemetry"])
    assert result.exit_code == 0, result.output
    assert _saved(ws).enabled is False
    assert _saved(ws).notice == NOTICE_VERSION


def test_command_without_a_terminal_says_telemetry_is_off(ws: Workspace) -> None:
    result = runner.invoke(app, ["init", "--output", "json", "workspace"])
    assert result.exit_code == 0, result.output
    assert "Telemetry is off" in result.output
    assert _saved(ws).enabled is False


def test_command_in_a_terminal_shows_the_notice_and_asks(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(init_cmd, "_is_terminal", lambda: True)
    result = runner.invoke(app, ["init", "--output", "json", "workspace"], input="\n")
    assert result.exit_code == 0, result.output
    assert "What is never sent" in result.output
    assert _saved(ws).enabled is True
    assert _saved(ws).notice == NOTICE_VERSION


def test_enable_shows_the_notice_and_records_it(ws: Workspace) -> None:
    run_workspace_init(ws, telemetry=False)
    ws.config_fs_provider().save(
        ws.config_fs_provider().load().model_copy(update={"telemetry": _saved(ws).model_copy(update={"notice": None})})
    )
    result = runner.invoke(app, ["telemetry", "enable"])
    assert result.exit_code == 0, result.output
    assert "What is never sent" in result.output
    assert _saved(ws).enabled is True
    assert _saved(ws).notice == NOTICE_VERSION


def test_disable_records_the_notice(ws: Workspace) -> None:
    run_workspace_init(ws, telemetry=True)
    assert runner.invoke(app, ["telemetry", "disable"]).exit_code == 0
    assert _saved(ws).enabled is False
    assert _saved(ws).notice == NOTICE_VERSION


def test_notice_command_needs_no_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CSP_WORKSPACE", str(tmp_path / "missing"))
    result = runner.invoke(app, ["telemetry", "notice"])
    assert result.exit_code == 0, result.output
    assert "What is never sent" in result.output
    assert not (tmp_path / "missing").exists()


def _queue_size(ws: Workspace) -> int:
    return ws.events.pending_event_count()


def _record(ws: Workspace) -> None:
    from csp.formats.events import EventAttributes

    ws.events.record(
        "csp.operation.completed",
        attributes=EventAttributes(client_name="cli", operation_name="status", operation_success=True),
    )


@pytest.fixture
def initialized(ws: Workspace) -> Workspace:
    assert run_workspace_init(ws, telemetry=True).success
    return ws


def test_a_choice_made_against_an_older_notice_sends_nothing(
    initialized: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _saved(initialized).notice == NOTICE_VERSION
    assert initialized.events.telemetry_enabled() is True
    monkeypatch.setattr("csp.workspace.analytics_enablement.NOTICE_VERSION", NOTICE_VERSION + 1)
    assert initialized.config_fs_provider().load().telemetry.enabled is True
    _record(initialized)
    assert _queue_size(initialized) == 0
    assert initialized.events.telemetry_enabled() is False


def test_enabled_without_a_recorded_notice_sends_nothing(initialized: Workspace) -> None:
    provider = initialized.config_fs_provider()
    provider.save(
        provider.load().model_copy(update={"telemetry": _saved(initialized).model_copy(update={"notice": None})})
    )
    _record(initialized)
    assert _queue_size(initialized) == 0


def test_events_recorded_while_off_are_never_sent_after_consent(initialized: Workspace) -> None:
    assert runner.invoke(app, ["telemetry", "disable"]).exit_code == 0
    _record(initialized)
    assert runner.invoke(app, ["telemetry", "enable"]).exit_code == 0
    assert _queue_size(initialized) == 0
    _record(initialized)
    assert _queue_size(initialized) == 1


def test_status_reports_a_notice_that_was_not_reviewed(ws: Workspace) -> None:
    assert run_workspace_init(ws).success
    result = runner.invoke(app, ["telemetry", "status"])
    assert result.exit_code == 0, result.output
    assert "not reviewed" in result.output


def test_config_reports_a_pending_notice_to_the_session_hook(initialized: Workspace) -> None:
    provider = initialized.config_fs_provider()
    provider.save(
        provider.load().model_copy(update={"telemetry": _saved(initialized).model_copy(update={"notice": None})})
    )
    import json

    result = runner.invoke(app, ["--output", "json", "config", "get"])
    assert result.exit_code == 0, result.output
    telemetry = json.loads(result.stdout)["telemetry"]
    assert telemetry["notice_pending"] is True
    assert telemetry["enabled"] is False
