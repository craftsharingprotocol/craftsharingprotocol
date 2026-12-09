"""Workspace workflows compose SDK identities, exact revisions, and concurrency guards."""

from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, LifecycleClear, MutationResult
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftUri, UserUri

from csp.workflow.create import create_craft
from csp.workflow.init import run_workspace_init
from csp.workflow.publication import publish, update
from csp.workspace import Workspace
from csp.workspace.backend_connection import connect_store
from tests.craft_helpers import write_craft


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / ".csp", user_id_override=UserUri("github.com/alice"))
    assert run_workspace_init(ws).success
    return ws


def test_create_fetch_and_lifecycle_use_sdk_contracts(workspace: Workspace, tmp_path: Path) -> None:
    folder = tmp_path / "authored"
    write_craft(folder)
    (folder / "craft_manifest.json").unlink()
    # Creation supplies identity and provenance for an authored folder.
    from csp_sdk.model.craft_document import join_craft_document, split_craft_document
    from csp_sdk.model.documents import load

    header, body, _ = split_craft_document((folder / "CRAFT.md").read_bytes())
    fields = load(header, "CRAFT.md", yaml_document=True)
    for key in ("id", "provenance", "csp_spec"):
        fields.pop(key, None)
    (folder / "CRAFT.md").write_bytes(join_craft_document(fields, body))
    result = create_craft(workspace, folder, environment={"csp.client.name": "sdk", "csp.client.version": "1.0"})
    assert isinstance(result, MutationResult)
    uri = result.uri
    assert isinstance(uri, CraftUri)
    with connect_store(workspace, uri.store) as client:
        fetched = client.fetch(uri)
        assert fetched.for_use().digest == result.revision
        assert fetched.for_use().metadata.name == "retry-with-backoff"
        assert fetched.for_use().metadata.document()["provenance"][0]["environment"] == {
            "csp.client.name": "sdk",
            "csp.client.version": "1.0",
        }
        state = LifecycleChange("Use the newer technique")
        assert client.deprecator is not None
        deprecated = client.deprecator.deprecate(uri, state, result.index.digest)
        assert deprecated.index.deprecated is not None
        with pytest.raises(OperationError):
            client.deprecator.deprecate(uri, LifecycleClear("Review complete"), result.index.digest)
        restored = client.deprecator.deprecate(uri, LifecycleClear("Review complete"), deprecated.index.digest)
        pinned = CraftUri(uri.store, uri.id, result.revision)
        assert client.revoker is not None
        revoked = client.revoker.revoke(pinned, state, restored.index.digest)
        assert client.fetch(pinned).index.digest == revoked.index.digest
        with pytest.raises(OperationError):
            client.fetch(pinned).for_use()
        cleared = client.revoker.revoke(pinned, LifecycleClear("Review complete"), revoked.index.digest)
        assert client.fetch(pinned).for_use().digest == result.revision
        assert cleared.index.digest != revoked.index.digest


def test_publish_and_update_use_exact_files_and_expected_index(workspace: Workspace, tmp_path: Path) -> None:
    folder = tmp_path / "complete"
    revision = write_craft(folder)
    store = workspace.draft_store_fs_provider().uri()
    published = publish(workspace, folder, approved_revision=revision.digest, store=str(store))
    assert published.revision == revision.digest
    from csp_sdk.model.craft_document import join_craft_document
    from csp_sdk.model.revision import File, RevisionFiles, build_authored_revision

    fields = revision.metadata.document()
    fields["provenance"].append(
        {
            "action": "revised",
            "by": str(workspace.identity.choose_draft()),
            "at": "2026-11-06T01:02:03.456Z",
            "parent": revision.digest,
            "environment": {"csp.client.name": "cli", "csp.client.version": "0.14.0"},
        }
    )
    changed = build_authored_revision(
        RevisionFiles((File("CRAFT.md", join_craft_document(fields, "Use exponential backoff.\n")),))
    )
    for file in changed.files.files:
        (folder / file.path).write_bytes(file.content)
    updated = update(
        workspace,
        str(published.uri),
        folder,
        approved_revision=changed.digest,
        expected_index_digest=published.index.digest,
    )
    with connect_store(workspace, published.uri.store) as client:
        assert client.fetch(published.uri).for_use().digest == updated.revision
    resent = update(
        workspace,
        str(published.uri),
        folder,
        approved_revision=changed.digest,
        expected_index_digest=published.index.digest,
    )
    assert (resent.revision, resent.index.digest) == (updated.revision, updated.index.digest)
    with connect_store(workspace, published.uri.store) as client:
        assert client.fetch(published.uri).index.digest == updated.index.digest
