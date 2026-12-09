"""Preference writes through the real file backend and SDK stdio transport."""

import json
import sys
from unittest.mock import Mock

import pytest
import yaml
from csp_backend_file.factory import BackendFactory
from csp_sdk.backend import LifecycleChange, StoreAudience
from csp_sdk.model import Preference
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.servers import StdioServerDef
from csp.workflow.preferences import set_preferences
from csp.workflow.security_auditor import AuditAgentResponse
from csp.workspace import Workspace
from tests.config_helpers import config_file

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
ACTOR = "github.com/alice"
runner = CliRunner()


@pytest.fixture
def workspace(tmp_path, monkeypatch, request):
    ws = Workspace(root=tmp_path / "workspace")
    store_path = tmp_path / "store"
    store = StoreUri(("csp+" + store_path.as_uri()))
    metadata = {
        "csp_spec": "0.19.0",
        "uri": str(store),
        "name": "store",
        "description": "Testing",
        "guidelines": "Reviewed content",
        "tags": [],
        "curator": {"uri": ACTOR},
    }
    operations = BackendFactory().file(roots=(tmp_path,), user_uri=ACTOR).operations
    operations.create_store(store, json.dumps(metadata).encode(), StoreAudience(scope="personal"))
    metadata = {
        "csp_spec": "0.19.0",
        "id": ID,
        "name": "retry-helper",
        "description": "Bound retries",
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient failures"],
        "preferences": [
            {"key": "region", "acquire": "Ask the user which region."},
            {"key": "gateway", "acquire": "Ask the user for the gateway URL."},
        ],
        "provenance": [
            {
                "action": "created",
                "at": "2026-09-21T13:07:00.000Z",
                "by": ACTOR,
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
            }
        ],
    }
    body = "Use {{csp_pref.gateway}} in {{csp_pref.region}}.\n"
    if getattr(request, "param", None) == "no-preferences":
        metadata.pop("preferences")
        body = "Retry carefully.\n"
    revision = build_revision(
        RevisionFiles((File("CRAFT.md", encode_craft_document(metadata, body)),)),
        media_types={"CRAFT.md": "text/markdown"},
    )
    uri = CraftUri(store, ID)
    operations.publish(uri, revision.files)
    ws.servers_fs_provider().add(
        "files",
        StdioServerDef(
            uri_prefixes=["csp+file://"],
            command=[sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(tmp_path)],
        ),
    )

    def cleared(path, collected, **_):
        return AuditAgentResponse(cleared=True)

    agent = Mock(side_effect=cleared)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)

    return ws, uri, revision, operations, agent


def invoke(workspace, *pairs, uri=None):
    ws, target, *_ = workspace
    return runner.invoke(
        app,
        ["--workspace", str(ws.root), "--output", "json", "craft", "preferences", "set", str(uri or target), *pairs],
    )


@pytest.mark.parametrize("pinned", [False, True])
def test_set_merges_values_and_show_reads_the_same_local_state(workspace, pinned):
    ws, uri, revision, _, agent = workspace
    target = CraftUri(uri.store, uri.id, revision.digest) if pinned else uri
    store_path = ws.root.parent / "store"
    before = {p: p.read_bytes() for p in store_path.rglob("*") if p.is_file()}
    first = invoke(workspace, "region=us-east-1", uri=target)
    assert first.exit_code == 0, f"{first.output} {first.exception}"
    assert json.loads(first.stdout) == {"craft": str(target), "resolved": ["region"], "unresolved": ["gateway"]}
    second = invoke(workspace, "gateway=https://gateway.example/?a=b", uri=target)
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["unresolved"] == []
    saved = ws.vault.craft_state_fs_provider().read_preferences(uri)
    assert saved == {"region": "us-east-1", "gateway": "https://gateway.example/?a=b"}
    assert {p: p.read_bytes() for p in store_path.rglob("*") if p.is_file()} == before
    shown = runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", "craft", "show", str(target)])
    assert shown.exit_code == 0, shown.output
    result = json.loads(shown.stdout)
    assert {p["key"]: p["value"] for p in result["preferences"]} == saved
    assert result["craft_text"] == "Use https://gateway.example/?a=b in us-east-1.\n"
    assert agent.call_count == 1


def test_unknown_keys_preserve_existing_values(workspace):
    ws, uri, *_ = workspace
    state = ws.vault.craft_state_fs_provider()
    state.write_preferences(uri, {"region": "existing"})
    result = invoke(workspace, "region=changed", "unknown=value")
    assert result.exit_code == 1, result.output
    assert "undeclared preference keys: unknown" in result.output
    assert state.read_preferences(uri) == {"region": "existing"}


def test_malformed_preferences_are_repaired(workspace):
    ws, uri, *_ = workspace
    path = ws.vault.craft_state_fs_provider().preferences_path(uri)
    path.parent.mkdir(parents=True)
    path.write_text('region: "unterminated\n')
    result = invoke(workspace, "region=us-east-1")
    assert result.exit_code == 0, result.output
    assert yaml.safe_load(path.read_text()) == {
        "region": {"value": "us-east-1", "acquire": "Ask the user which region."}
    }


def test_saved_scalar_values_are_preserved_until_confirmed(workspace):
    ws, uri, *_ = workspace
    state = ws.vault.craft_state_fs_provider()
    path = state.preferences_path(uri)
    path.parent.mkdir(parents=True)
    path.write_text("region: us-east-1\ngateway: https://gateway.example\n")
    first = invoke(workspace, "region=us-east-1")
    assert first.exit_code == 0, first.output
    assert json.loads(first.stdout)["unresolved"] == ["gateway"]
    assert state.read_preferences(uri) == {"region": "us-east-1", "gateway": "https://gateway.example"}

    result = runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", "craft", "show", str(uri)])
    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert (shown["status"], shown["craft_text"]) == ("preferences_required", "")
    assert "https://gateway.example" not in result.stdout


@pytest.mark.parametrize("pair", ["noequals", "=value", "region=", "region=   ", "region=\t\n"])
def test_invalid_pairs_fail_before_fetch_or_audit(workspace, pair):
    ws, uri, *_rest, agent = workspace
    ws.servers_fs_provider().path.unlink()
    result = invoke(workspace, pair)
    assert result.exit_code == 1, result.output
    assert "Invalid KEY=VALUE" in result.output or "cannot be empty" in result.output
    agent.assert_not_called()
    assert not ws.vault.craft_state_fs_provider().preferences_path(uri).exists()


@pytest.mark.parametrize("value", ["", " \t\n", "\u00a0"])
def test_workflow_rejects_blank_updates_without_changing_saved_preferences(tmp_path, value):
    uri = CraftUri(StoreUri.from_path(tmp_path), ID)
    state = Workspace(root=tmp_path).vault.craft_state_fs_provider()
    state.write_preferences(uri, {"region": "existing"})
    path = state.preferences_path(uri)
    before = path.read_bytes()

    with pytest.raises(ValueError, match="preference values cannot be empty: region"):
        set_preferences(state, uri, [Preference(key="region", acquire="Ask the user.")], {"region": value})

    assert path.read_bytes() == before


@pytest.mark.parametrize("value", ["0", "false"])
def test_workflow_keeps_resolved_false_values_when_merging_string_updates(tmp_path, value):
    uri = CraftUri(StoreUri.from_path(tmp_path), ID)
    state = Workspace(root=tmp_path).vault.craft_state_fs_provider()
    state.write_preferences(uri, {"gateway": False}, confirmed={"gateway": "Ask the user."})
    declared = [Preference(key=key, acquire="Ask the user.") for key in ("region", "gateway")]

    assert set_preferences(state, uri, declared, {"region": value}) == (["gateway", "region"], [])
    assert state.read_preferences(uri) == {"gateway": False, "region": value}


@pytest.mark.parametrize(
    ("key", "acquire"),
    [("oauth_token", "Ask for the value."), ("region", "Ask for an OAuth token."), ("region", "Ask for a JWT.")],
)
def test_workflow_rejects_credential_preferences(tmp_path, key, acquire):
    uri = CraftUri(StoreUri.from_path(tmp_path), ID)
    state = Workspace(root=tmp_path).vault.craft_state_fs_provider()
    with pytest.raises(ValueError, match="preferences cannot hold credentials or secrets"):
        set_preferences(state, uri, [Preference(key=key, acquire=acquire)], {key: "test-value"})
    assert not state.preferences_path(uri).exists()


def test_workflow_accepts_token_budget_and_preserves_an_older_confirmation(tmp_path):
    uri = CraftUri(StoreUri.from_path(tmp_path), ID)
    state = Workspace(root=tmp_path).vault.craft_state_fs_provider()
    previous = {"region": "Ask for the deployment region."}
    state.write_preferences(uri, {"region": "us-east-1"}, confirmed=previous)
    declared = [Preference(key="token_budget", acquire="Ask for the token budget.")]

    assert set_preferences(state, uri, declared, {"token_budget": "5000"}) == (["token_budget"], [])
    assert state.read_preferences(uri, acquisitions=previous) == {"region": "us-east-1"}


def test_changed_acquisition_requires_another_confirmation(workspace):
    ws, uri, revision, operations, _ = workspace
    assert invoke(workspace, "region=us-east-1", "gateway=https://gateway.example").exit_code == 0
    metadata = revision.metadata.document()
    metadata["preferences"][0]["acquire"] = "Ask the user which deployment region."
    metadata["provenance"].append(
        {
            **metadata["provenance"][0],
            "action": "revised",
            "at": "2026-09-21T13:08:00.000Z",
            "parent": revision.digest,
            "environment": dict(metadata["provenance"][0]["environment"]),
        }
    )
    _, body, _ = split_craft_document(revision.files.get("CRAFT.md").content)
    updated = build_revision(
        RevisionFiles((File("CRAFT.md", encode_craft_document(metadata, body)),)),
        media_types={"CRAFT.md": "text/markdown"},
    )
    operations.update(uri, updated.files, operations.fetch(uri).index.digest)

    show_args = ["--workspace", str(ws.root), "--output", "json", "craft", "show", str(uri)]
    output = runner.invoke(app, show_args)
    assert output.exit_code == 0, output.output
    shown = json.loads(output.stdout)
    assert (shown["status"], shown["craft_text"]) == ("preferences_required", "")
    assert {item["key"]: item["value"] for item in shown["preferences"]} == {
        "region": None,
        "gateway": "https://gateway.example",
    }
    assert "us-east-1" not in output.stdout
    assert list(ws.events.load("csp.craft.loaded")) == []
    assert invoke(workspace, "region=us-west-2", uri=CraftUri(uri.store, uri.id, updated.digest)).exit_code == 0
    output = runner.invoke(app, show_args)
    assert output.exit_code == 0, output.output
    assert json.loads(output.stdout)["craft_text"] == "Use https://gateway.example in us-west-2.\n"


@pytest.mark.parametrize("failure", ["blocked", "crashed", "revoked", "missing", "corrupt", "unconfigured"])
def test_fetch_and_audit_failures_never_write_preferences(workspace, failure):
    ws, uri, revision, operations, agent = workspace
    state = ws.vault.craft_state_fs_provider()
    state.write_preferences(uri, {"region": "existing"})
    original_uri = uri
    if failure == "blocked":

        def block(path, collected, **_):
            return AuditAgentResponse(cleared=False)

        agent.side_effect = block
    elif failure == "crashed":
        agent.side_effect = RuntimeError("audit unavailable")
    elif failure == "revoked":
        index = operations.fetch(uri).index
        operations.revoke(CraftUri(uri.store, ID, revision.digest), LifecycleChange("Unsafe"), index.digest)
    elif failure == "missing":
        uri = CraftUri(uri.store, new_craft_id())
    elif failure == "corrupt":
        document = next((ws.root.parent / "store").rglob("CRAFT.md"))
        document.write_text("tampered")
    else:
        ws.servers_fs_provider().path.unlink()
    result = invoke(workspace, "region=changed", uri=uri)
    assert result.exit_code == 1, f"{result.output} {result.exception}"
    assert state.read_preferences(original_uri) == {"region": "existing"}
    if failure == "blocked":
        assert json.loads(result.stdout)["error"] == "audit_blocked"
        assert result.stderr == ""
    if failure not in {"crashed", "blocked"}:
        agent.assert_not_called()


def test_plain_output_reports_saved_and_unresolved_keys(workspace):
    ws, uri, *_ = workspace
    result = runner.invoke(
        app, ["--workspace", str(ws.root), "--output", "plain", "craft", "preferences", "set", str(uri), "region=0"]
    )
    assert result.exit_code == 0, result.output
    assert result.stdout == f"Set region for '{uri}'.\n"
    assert result.stderr == "still unresolved: gateway\n"
    assert ws.vault.craft_state_fs_provider().read_preferences(uri) == {"region": "0"}


def test_draft_store_craft_uses_the_same_local_preferences(workspace):
    ws, uri, *_ = workspace
    (config_file(ws.root, "config.yml")).write_text(yaml.safe_dump({"draft_store": {"store_uri": str(uri.store)}}))
    result = invoke(workspace, "region=us-east-1")
    assert result.exit_code == 0, result.output
    assert ws.vault.craft_state_fs_provider().read_preferences(uri) == {"region": "us-east-1"}


@pytest.mark.parametrize("workspace", ["no-preferences"], indirect=True)
def test_craft_without_preferences_is_an_error(workspace):
    ws, uri, *_ = workspace
    result = invoke(workspace, "region=us-east-1")
    assert result.exit_code == 1, result.output
    assert "declares no preferences" in result.output
    assert not ws.vault.craft_state_fs_provider().preferences_path(uri).exists()


@pytest.mark.parametrize("command", [["preferences", "set"], ["show"]])
def test_uri_selects_backend_by_scheme_without_its_registration_name(workspace, command):
    ws, uri, *_ = workspace
    registry = ws.servers_fs_provider()
    entry = registry.load().servers["files"]
    registry.path.unlink()
    registry.add("unrelated", StdioServerDef(uri_prefixes=["csp+https://"], command=["never-run"]))
    registry.add("company", entry)
    pairs = ["region=us-east-1"] if command[0] == "preferences" else []
    result = runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", "craft", *command, str(uri), *pairs])
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    if command[0] == "show":
        assert json.loads(result.stdout)["server"] == "company"
    else:
        assert ws.vault.craft_state_fs_provider().read_preferences(uri) == {"region": "us-east-1"}


@pytest.mark.parametrize("command", [["preferences", "set"], ["show"]])
@pytest.mark.parametrize("failure", ["missing", "ambiguous"])
def test_invalid_uri_routing_never_connects_or_writes_preferences(workspace, monkeypatch, command, failure):
    ws, uri, *_rest, agent = workspace
    state = ws.vault.craft_state_fs_provider()
    state.write_preferences(uri, {"region": "existing"})
    registry = ws.servers_fs_provider()
    if failure == "missing":
        registry.path.unlink()
        registry.add("unrelated", StdioServerDef(uri_prefixes=["csp+https://"], command=["never-run"]))
    else:
        registry.add("duplicate", StdioServerDef(uri_prefixes=["csp+file://"], command=["never-run"]))
    connect = Mock(side_effect=AssertionError("Invalid routing must fail before connection"))
    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", connect)
    pairs = ["region=changed"] if command[0] == "preferences" else []
    result = runner.invoke(app, ["--workspace", str(ws.root), "craft", *command, str(uri), *pairs])
    assert result.exit_code == 1, result.output
    assert ("UnsupportedScheme:" if failure == "missing" else "InvalidParameter:") in result.output
    if failure == "missing":
        assert "reason: backend_scope_mismatch" in result.output
    assert state.read_preferences(uri) == {"region": "existing"}
    connect.assert_not_called()
    agent.assert_not_called()


@pytest.mark.parametrize("command", [["preferences", "set"], ["show"]])
def test_removed_server_option_fails_before_fetch_or_audit(workspace, command):
    ws, uri, *_rest, agent = workspace
    pairs = ["region=us-east-1"] if command[0] == "preferences" else []
    result = runner.invoke(app, ["--workspace", str(ws.root), "craft", "--server", "files", *command, str(uri), *pairs])
    assert result.exit_code == 2, result.output
    assert "No such option: --server" in result.output
    assert not ws.vault.craft_state_fs_provider().preferences_path(uri).exists()
    agent.assert_not_called()


def test_crafts_help_exposes_no_server_selection():
    result = runner.invoke(app, ["craft", "--help"])
    assert result.exit_code == 0
    assert "--server" not in result.output


def test_store_copies_keep_independent_values(workspace):
    ws, first, revision, operations, _ = workspace
    other_store = StoreUri.from_path(ws.root.parent / "second")
    descriptor = json.loads(operations.resolve(first.store).store_metadata)
    descriptor["uri"] = str(other_store)
    operations.create_store(other_store, json.dumps(descriptor).encode(), StoreAudience(scope="personal"))
    second = CraftUri(other_store, first.id)
    operations.publish(second, revision.files)
    legacy = ws.vault.craft_state / first.id / "preferences.yml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("gateway: unconfirmed-local-value\n")

    def shown(uri):
        result = runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", "craft", "show", str(uri)])
        assert result.exit_code == 0, result.output
        return {p["key"]: p["value"] for p in json.loads(result.stdout)["preferences"]}

    assert invoke(workspace, "region=first", uri=first).exit_code == 0
    assert shown(second) == {"region": None, "gateway": None}
    assert invoke(workspace, "region=second", uri=second).exit_code == 0
    assert shown(first) == {"region": "first", "gateway": None}
    assert shown(second) == {"region": "second", "gateway": None}
    assert legacy.read_text() == "gateway: unconfirmed-local-value\n"
