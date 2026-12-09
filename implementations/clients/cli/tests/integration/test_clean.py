"""Tests for the destination-aware clean workflow."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from csp_sdk.backend import StoreAudience
from csp_sdk.model.identity import StoreUri

from csp.formats.store import StoreRegistration
from csp.workflow.clean import CleanAgentResponse, CleanDestination, run_clean_agent
from csp.workspace import Workspace


def _destination() -> CleanDestination:
    return CleanDestination(
        store_uri="csp+https://github.com/alice/work",
        name="work",
        store_audience=StoreAudience(scope="personal"),
    )


@pytest.mark.parametrize("selector", ["team", "csp+https://github.com/alice/work", "alice/work"])
@pytest.mark.parametrize("scope", ["personal", "shared", "organization", "public"])
def test_clean_resolves_store_alias_through_backend(tmp_path, monkeypatch, selector, scope):
    from csp.formats.servers import StdioServerDef
    from csp.workflow.clean import _resolve_destinations

    ws = Workspace(root=tmp_path)
    ws.vault.stores_fs_provider().configure(
        StoreRegistration(StoreUri("csp+https://github.com/alice/work"), alias="team")
    )
    ws.servers_fs_provider().add("team", StdioServerDef(uri_prefixes=["csp+https://"], command=["never-run"]))
    calls = []

    def resolve(uri):
        calls.append(str(uri))
        return SimpleNamespace(
            store_uri=uri,
            store_metadata=b'{"name":"work"}',
            store_audience=StoreAudience(scope=scope),
            store_metadata_digest="sha256:" + "a" * 64,
        )

    @contextmanager
    def connect(*args, **kwargs):
        yield SimpleNamespace(store_resolver=SimpleNamespace(resolve=resolve))

    monkeypatch.setattr("csp.workflow.clean._connect", connect)

    (destination,) = _resolve_destinations([selector], ws)
    assert destination.store_audience.scope == scope
    assert destination.metadata_digest
    assert calls == ["csp+https://github.com/alice/work"]


def test_clean_reports_malformed_registry_before_running_agent(tmp_path):
    from typer.testing import CliRunner

    from csp.cli import app

    ws = Workspace(root=tmp_path / ".csp")
    registry = ws.vault.config_dir / "stores.yml"
    registry.parent.mkdir(parents=True)
    registry.write_text("broken: [")

    result = CliRunner().invoke(
        app,
        [
            "--workspace",
            str(ws.root),
            "craft",
            "clean",
            "csp+https://github.com/alice/work#craft_4z3gq4mysx9j79mr9dby5grfgq",
            "--store",
            "team",
        ],
    )

    assert result.exit_code == 1
    assert "ERROR:" in result.output
    assert registry.read_text() == "broken: ["


def test_a_craft_folder_is_refused(tmp_path):
    from typer.testing import CliRunner

    from csp.cli import app

    folder = tmp_path / "craft"
    folder.mkdir()
    result = CliRunner().invoke(
        app, ["--workspace", str(tmp_path / ".csp"), "craft", "clean", str(folder), "--store", "team"]
    )

    assert result.exit_code == 1
    assert "CraftUri" in result.output


def test_run_clean_agent_invokes_the_packaged_runner_with_destinations(tmp_path: Path) -> None:
    craft_path = tmp_path / "craft"
    preferences_path = tmp_path / "prefs" / "preferences.yml"
    reply = {"success": True, "craft_path": str(craft_path), "findings": [], "preferences": []}

    with patch("csp.workflow.clean.run_isolated", return_value=reply) as run:
        result = run_clean_agent(craft_path, [_destination()], preferences_path, workspace=tmp_path / ".csp")

    assert result.success is True
    assert run.call_args.args == ("clean",)
    kwargs = run.call_args.kwargs
    assert kwargs["add_dirs"] == [str(craft_path), str(preferences_path.parent)]
    assert kwargs["workspace"] == tmp_path / ".csp"
    assert kwargs["allowed_tools"] == (
        f"Read(/{craft_path}/**),Edit(/{craft_path}/**),Read(/{preferences_path}),Edit(/{preferences_path})"
    )
    assert f"preferences_path: {preferences_path}" in kwargs["prompt"]
    assert '"store_audience":{"scope":"personal"}' in kwargs["prompt"]


def _run_with_result(tmp_path: Path, result: object) -> CleanAgentResponse:
    with patch("csp.workflow.clean.run_isolated", return_value=result):
        return run_clean_agent(tmp_path / "craft", [_destination()], tmp_path / "prefs" / "preferences.yml")


def test_run_clean_agent_extracts_fenced_json_from_prose(tmp_path: Path) -> None:
    body = json.dumps({"success": True, "findings": [], "questions": ["May the example be redistributed?"]})
    result = _run_with_result(tmp_path, f"Cleaned the craft.\n\n```json\n{body}\n```\n")

    assert result.success is True
    assert result.questions == ["May the example be redistributed?"]


def test_run_clean_agent_rejects_prose_without_json(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="invalid clean-agent response"):
        _run_with_result(tmp_path, "All clean, nothing to report.")


def test_run_clean_agent_rejects_prose_with_malformed_fenced_json(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="invalid clean-agent response"):
        _run_with_result(tmp_path, "Done.\n\n```json\n{not json}\n```\n")


def test_run_clean_agent_rejects_unsuccessful_agent_result(tmp_path: Path) -> None:
    with (
        patch("csp.workflow.clean.run_isolated", return_value={"success": False, "error": "unsafe"}),
        pytest.raises(RuntimeError, match="unsafe"),
    ):
        run_clean_agent(tmp_path / "craft", [_destination()], tmp_path / "prefs" / "preferences.yml")
