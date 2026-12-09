"""Local authoring audits and complete revisions fetched through real CSP backends."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_backend_file.factory import BackendFactory
from csp_sdk.backend import StoreAudience
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.identity import CraftUri, StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.craft_state import AuditedFile
from csp.formats.servers import StdioServerDef
from csp.workflow.security_auditor import AuditAgentResponse
from csp.workspace import Workspace
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.rpc_helpers import CRAFT_URI, PEER, REVISION

URI = CRAFT_URI
ID = URI.id
runner = CliRunner()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return Workspace(root=root)


def configure(ws, mode="normal"):
    capture = ws.root / "rpc.jsonl"
    ws.servers_fs_provider().add(
        "github",
        StdioServerDef(
            uri_prefixes=["csp+https://"],
            identity="github",
            command=[sys.executable, str(PEER), str(capture), "fetch", mode],
        ),
    )
    return capture


def invoke(ws, target):
    return runner.invoke(app, ["--workspace", str(ws.root), "--output", "json", "craft", "audit", str(target)])


def verdict_agent(path, collected=None, *, cleared=True, **_):
    assert "scripts/retry.sh" in collected.content
    assert "#!/bin/sh" in collected.content
    return AuditAgentResponse(cleared=cleared)


def cleared_agent(path, collected=None, **_):
    return AuditAgentResponse(cleared=True)


def snapshot(directory):
    return {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


@pytest.mark.parametrize("pinned", [False, True])
def test_uri_fetches_complete_revision_and_records_digest_verdict(workspace, monkeypatch, pinned):
    capture = configure(workspace)
    fetched = workspace.fetched_fs_provider()
    directory = fetched.revision_dir(ID, REVISION.digest)

    def inspect(staged, collected, **_):
        assert not staged.is_relative_to(fetched.directory)
        assert not directory.exists()
        assert (staged / "scripts/retry.sh").stat().st_mode & 0o111 == 0
        return verdict_agent(staged, collected)

    agent = Mock(side_effect=inspect)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    uri = CraftUri(URI.store, ID, REVISION.digest) if pinned else URI
    result = invoke(workspace, uri)
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    assert json.loads(result.stdout)["cleared"] is True
    assert (Path(json.loads(result.stdout)["craft_path"]) / "scripts" / "retry.sh").read_bytes() == (
        REVISION.files.get("scripts/retry.sh").content
    )
    agent.assert_called_once()
    state = workspace.vault.craft_state_fs_provider()
    record = state.read_audit_record(ID, REVISION.digest.removeprefix("sha256:"), context="local")
    assert record.cleared
    assert record.audited_files == {file.path: AuditedFile.from_file(file) for file in REVISION.files.files}
    records = [json.loads(line) for line in capture.read_text().splitlines()]
    requests = [
        item
        for record in records
        for item in (record["request"] if isinstance(record["request"], list) else [record["request"]])
    ]
    methods = [request["method"] for request in requests]
    assert methods[0] == "rpc.discover"
    assert "crafts/fetch" in methods
    assert "crafts/assets/fetch" in methods
    assert [request["params"]["craft_uri"] for request in requests if request["method"] == "crafts/fetch"] == [str(uri)]
    assert all(
        method in {"rpc.discover", "stores/resolve", "crafts/fetch", "crafts/assets/fetch"} for method in methods
    )
    assert not workspace.vault.stores_yml.exists()


@pytest.mark.parametrize("mode", ["permission", "invalid-store", "tampered-file"])
def test_failed_fetch_never_runs_agent_or_records_verdict(workspace, monkeypatch, mode):
    configure(workspace, mode)
    agent = Mock()
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    result = invoke(workspace, URI)
    assert result.exit_code == 1, f"{result.output} {result.exception}"
    error = json.loads(result.stdout)["error"]
    assert error["code"] == ("PermissionDenied" if mode == "permission" else "InvalidStoredData")
    assert error["action"] == ("request_access" if mode == "permission" else "repair_store")
    assert result.stderr == ""
    agent.assert_not_called()
    assert not workspace.vault.craft_state_fs_provider().has_audit_records(ID)


@pytest.mark.parametrize(
    "target", ["csp+https://github.com/alice/store#", "csp+https://github.com/alice/store#retry-helper"]
)
def test_invalid_uri_does_not_become_a_local_path(workspace, monkeypatch, target):
    agent = Mock()
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    result = invoke(workspace, target)
    assert result.exit_code == 1, result.output
    agent.assert_not_called()


@pytest.mark.parametrize("ambiguous", [False, True])
def test_uri_requires_one_registered_backend(workspace, monkeypatch, ambiguous):
    if ambiguous:
        configure(workspace)
        workspace.servers_fs_provider().add(
            "other", StdioServerDef(uri_prefixes=["csp+https://"], command=["never-run"])
        )
    agent = Mock()
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    result = invoke(workspace, URI)
    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)["error"]
    assert error["code"] == ("InvalidParameter" if ambiguous else "UnsupportedScheme")
    if not ambiguous:
        assert error["reason"] == "backend_scope_mismatch"
    assert result.stderr == ""
    agent.assert_not_called()


@pytest.mark.parametrize("target_kind", ["directory", "document", "cwd"])
def test_local_draft_audits_without_backend_or_manifest(workspace, tmp_path, monkeypatch, target_kind):
    directory = tmp_path / "draft#1"
    directory.mkdir()
    for file in REVISION.files.files:
        if file.path == "craft_manifest.json":
            continue
        path = directory / file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(file.content)
        path.chmod(0o755 if file.executable else 0o644)
    revision = read_revision(directory)
    before = snapshot(directory)

    def inspect(staged, collected, **_):
        assert staged.is_relative_to(workspace.root / ".scratch" / "audit")
        assert (staged / "craft_manifest.json").read_bytes() == revision.files.get("craft_manifest.json").content
        assert (staged / "scripts/retry.sh").stat().st_mode & 0o111 == 0
        return verdict_agent(staged, collected)

    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", inspect)
    monkeypatch.setattr("csp.workflow.audit.connect_store", lambda *a, **kw: pytest.fail("local audit used RPC"))
    target = directory / "CRAFT.md" if target_kind == "document" else directory
    if target_kind == "cwd":
        monkeypatch.chdir(directory)
        target = Path(".")
    result = invoke(workspace, target)
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    assert json.loads(result.stdout)["cleared"] is True
    record = workspace.vault.craft_state_fs_provider().read_audit_record(
        ID, revision.digest.removeprefix("sha256:"), context="publication"
    )
    assert record.cleared
    assert record.audited_files == {file.path: AuditedFile.from_file(file) for file in revision.files.files}
    assert snapshot(directory) == before


@pytest.mark.parametrize("unavailable", [False, True])
@pytest.mark.parametrize("short", [False, True])
def test_file_uri_fetches_through_registered_backend(workspace, tmp_path, monkeypatch, unavailable, short):
    root = tmp_path / "stores"
    root.mkdir()
    backend = BackendFactory().file(roots=(root,), user_uri="github.com/alice")
    client = Client(backend, MemoryIndexState())
    store = StoreUri(("csp+" + (root / "example").as_uri()))
    client.store_creator.create(
        store,
        json.dumps(
            {
                "csp_spec": "0.19.0",
                "uri": str(store),
                "name": "example",
                "description": "Test",
                "guidelines": "Review",
                "tags": [],
                "curator": {"uri": "github.com/alice"},
            }
        ).encode(),
        StoreAudience(scope="personal"),
    )
    uri = CraftUri(store, ID)
    client.publisher.publish(uri, REVISION.files)
    before = snapshot(root)
    command = [sys.executable, "-m", "csp_backend_file", "serve", "--stdio", "--root", str(root)]
    workspace.servers_fs_provider().add(
        "local",
        StdioServerDef(
            uri_prefixes=["csp+file://"],
            command=["missing-csp-backend-executable"] if unavailable else command,
        ),
    )
    agent = Mock(side_effect=verdict_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    target = str(uri).replace("csp+file://", "csp+file:") if short else str(uri)
    result = invoke(workspace, target)
    assert result.exit_code == (1 if unavailable else 0), f"{result.output} {result.exception}"
    assert agent.call_count == (0 if unavailable else 1)
    assert snapshot(root) == before


def test_audit_rejects_content_changed_by_agent(workspace, monkeypatch):
    configure(workspace)

    def changing_agent(path, collected, **_):
        response = verdict_agent(path, collected)
        (path / "scripts" / "retry.sh").write_text("changed during audit\n")
        return response

    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", changing_agent)
    result = invoke(workspace, URI)
    assert result.exit_code == 1, result.output
    assert "changed while it was being audited" in result.output
    assert not workspace.vault.craft_state_fs_provider().has_audit_records(ID)


def test_complete_uri_audit_satisfies_show_audit_gate(workspace, monkeypatch):
    configure(workspace)
    agent = Mock(side_effect=verdict_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    audited = invoke(workspace, URI)
    assert audited.exit_code == 0, audited.output
    agent.reset_mock()
    shown = runner.invoke(app, ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)])
    assert shown.exit_code == 0, f"{shown.output} {shown.exception}"
    assert json.loads(shown.stdout)["revision"] == REVISION.digest
    agent.assert_not_called()


def test_remote_audit_repairs_stale_executable_state_after_clearance(workspace, monkeypatch):
    configure(workspace)
    fetched = workspace.fetched_fs_provider()
    directory = fetched.revision_dir(ID, REVISION.digest)
    script = directory / "scripts/retry.sh"
    document = directory / "CRAFT.md"
    fetched.materialize(ID, REVISION.digest, REVISION.files.files)
    script.chmod(0o600)
    document.chmod(0o700)

    def inspect(staged, collected, **_):
        assert (staged / "scripts/retry.sh").stat().st_mode & 0o111 == 0
        assert (staged / "CRAFT.md").stat().st_mode & 0o111 == 0
        assert script.stat().st_mode & 0o111 == 0
        assert document.stat().st_mode & 0o111
        return verdict_agent(staged, collected)

    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", inspect)
    result = invoke(workspace, URI)
    assert result.exit_code == 0, result.output
    assert script.stat().st_mode & 0o111
    assert document.stat().st_mode & 0o111 == 0
    assert script.read_bytes() == REVISION.files.get("scripts/retry.sh").content
    assert document.read_bytes() == REVISION.files.get("CRAFT.md").content


def test_cached_verdict_does_not_bypass_backend_fetch(workspace, monkeypatch):
    configure(workspace)
    agent = Mock(side_effect=verdict_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    first = invoke(workspace, URI)
    assert first.exit_code == 0, first.output
    agent.reset_mock()
    workspace.servers_fs_provider().path.unlink()
    configure(workspace, "permission")
    result = invoke(workspace, URI)
    assert result.exit_code == 1, result.output
    assert "denied" in result.output
    agent.assert_not_called()


@pytest.mark.parametrize("cleared", [False, True])
def test_remote_verdict_preserves_cli_output_and_exit_status(workspace, monkeypatch, cleared):
    configure(workspace)
    monkeypatch.setattr(
        "csp.workflow.security_auditor.run_audit_agent",
        lambda path, collected, **_: verdict_agent(path, collected, cleared=cleared),
    )
    result = invoke(workspace, URI)
    assert result.exit_code == (0 if cleared else 1), result.output
    output = json.loads(result.stdout)
    directory = workspace.fetched_fs_provider().revision_dir(ID, REVISION.digest)
    assert output["cleared"] is cleared
    assert output["craft_path"] == str(directory)
    assert directory.is_dir() is cleared
    assert not list((workspace.root / ".scratch" / "audit").iterdir())


def _show(workspace):
    return runner.invoke(app, ["--workspace", str(workspace.root), "--output", "json", "craft", "show", str(URI)])


def _bump_registry_version(workspace) -> None:
    registry = workspace.auditors_fs_provider().path
    registry.write_text(registry.read_text().replace("version: '1'", "version: '2'"))


def test_a_registry_change_while_waiting_for_the_lock_keeps_the_saved_assessment(workspace, monkeypatch):
    configure(workspace)
    agent = Mock(side_effect=cleared_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    assert invoke(workspace, URI).exit_code == 0
    agent.reset_mock()
    provider = type(workspace.fetched_fs_provider())
    lock = provider.lock

    def reconfiguring_lock(self, craft_id):
        _bump_registry_version(workspace)
        return lock(self, craft_id)

    monkeypatch.setattr(provider, "lock", reconfiguring_lock)
    shown = _show(workspace)
    assert shown.exit_code == 0, f"{shown.output} {shown.exception}"
    agent.assert_not_called()


def test_an_explicit_audit_after_a_registry_change_runs_the_auditors_again(workspace, monkeypatch):
    configure(workspace)
    agent = Mock(side_effect=cleared_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    assert invoke(workspace, URI).exit_code == 0
    agent.reset_mock()
    _bump_registry_version(workspace)
    assert invoke(workspace, URI).exit_code == 0
    agent.assert_called_once()


@pytest.mark.parametrize("registry", ["", "auditors: {}\n"])
def test_a_cached_assessment_still_requires_a_usable_registry(workspace, monkeypatch, registry):
    configure(workspace)
    agent = Mock(side_effect=cleared_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    assert invoke(workspace, URI).exit_code == 0
    agent.reset_mock()
    workspace.auditors_fs_provider().path.write_text(registry)
    shown = _show(workspace)
    assert shown.exit_code == 1, shown.output
    assert "invalid auditor registry" in shown.output
    agent.assert_not_called()


def _publication_record(ws, *, cleared):  # noqa: ANN001, ANN202
    from csp.formats.sharing import SharingConditions
    from csp.testing.auditors import record_audit

    conditions = SharingConditions(store_metadata_digest="sha256:" + "c" * 64)
    return record_audit(
        ws.root,
        REVISION,
        cleared=cleared,
        message="" if cleared else "public-store: audience-exposure",
        destinations={str(URI.store): conditions},
        context="publication",
    )


def test_a_record_in_the_previous_layout_does_not_block_a_remote_audit(workspace, monkeypatch):
    configure(workspace)
    previous = workspace.vault.craft_state_fs_provider().directory / ID / "audits"
    previous.mkdir(parents=True)
    (previous / f"{REVISION.digest.removeprefix('sha256:')}.audit.yaml").write_text(
        "schema_version: 1\naudited_files: {}\nauditors: []\n"
    )
    agent = Mock(side_effect=cleared_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    result = invoke(workspace, URI)
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    agent.assert_called_once()


def test_a_remote_audit_keeps_the_publication_record_of_the_same_bytes(workspace, monkeypatch):
    configure(workspace)
    publication = _publication_record(workspace, cleared=True)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", Mock(side_effect=cleared_agent))
    result = invoke(workspace, URI)
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    state = workspace.vault.craft_state_fs_provider()
    digest = REVISION.digest.removeprefix("sha256:")
    assert state.read_audit_record(ID, digest, context="publication") == publication
    assert state.read_audit_record(ID, digest, context="local").destinations == {}


def test_a_blocked_publication_audit_does_not_block_local_use(workspace, monkeypatch):
    configure(workspace)
    _publication_record(workspace, cleared=False)
    agent = Mock(side_effect=cleared_agent)
    monkeypatch.setattr("csp.workflow.security_auditor.run_audit_agent", agent)
    result = invoke(workspace, URI)
    assert result.exit_code == 0, f"{result.output} {result.exception}"
    assert json.loads(result.stdout)["cleared"] is True
    agent.assert_called_once()
