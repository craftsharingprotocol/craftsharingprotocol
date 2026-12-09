"""Exercise one CLI mutation through the real SDK and backend process."""

import base64
import json

import pytest
import yaml
from csp_sdk.model.identity import StoreUri

from csp.cli import app
from csp.formats.store import StoreRegistration
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.config_helpers import config_file, write_config
from tests.rpc_helpers import (
    ID,
    REVISION,
    audit,
    configure,
    current_digest,
    invoke,
    method,
    records,
    runner,
    write_revision,
)


def test_publishing_decline_survives_edits_and_blocks_a_different_destination(mutation_workspace):
    from csp.workflow.declines import set_declined
    from csp.workspace import Workspace

    root, authoring = mutation_workspace
    ws = Workspace(root=root)
    target = ID
    set_declined(ws, target, declined=True, action="publish", reason="Keep private")
    (authoring / "craft_manifest.json").unlink()
    with (authoring / "CRAFT.md").open("ab") as file:
        file.write(b"\nAn edited draft.\n")
    result, capture = invoke(mutation_workspace, "publish")
    assert result.exit_code == 1, result.output
    assert "Keep private" in result.output
    assert "declines remove" in result.output
    assert records(capture) == []
    set_declined(ws, target, declined=False, action="publish")
    result, _ = invoke(mutation_workspace, "publish")
    assert result.exit_code == 0, result.output


def test_revision_decline_blocks_exact_bytes_but_allows_an_edited_revision(mutation_workspace):
    from csp.workflow.declines import set_declined
    from csp.workspace import Workspace

    root, authoring = mutation_workspace
    ws = Workspace(root=root)
    set_declined(ws, REVISION.digest, declined=True, action="publish", reason="Review this revision")
    result, capture = invoke(mutation_workspace, "publish")
    assert result.exit_code == 1, result.output
    assert "Review this revision" in result.output
    assert records(capture) == []
    (authoring / "craft_manifest.json").unlink()
    with (authoring / "CRAFT.md").open("ab") as file:
        file.write(b"\nA different revision.\n")
    result, _ = invoke(mutation_workspace, "publish")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["revision"] != REVISION.digest
    assert ws.vault.declines_fs_provider().list(action="publish")[0].target == REVISION.digest


@pytest.mark.parametrize("target", [ID, REVISION.digest])
def test_publishing_decline_preserves_writes_to_the_local_draft_store(mutation_workspace, target):
    from csp_backend_file.factory import BackendFactory
    from csp_sdk.client import Client, MemoryIndexState
    from csp_sdk.model.craft_document import split_craft_document

    from csp.ops.draft_store import create_draft_store, draft_metadata
    from csp.workflow.declines import set_declined
    from csp.workspace import Workspace

    root, _ = mutation_workspace
    authoring = root / "candidate"
    write_revision(authoring, REVISION)
    ws = Workspace(root=root)
    store = ws.draft_store_fs_provider().uri()
    ws.draft_store_fs_provider().prepare()
    by = str(ws.identity.choose_draft())
    backend = BackendFactory().file(roots=(ws.draft_store_fs_provider().path().parent,), user_uri=by)
    client = Client(backend, MemoryIndexState())
    create_draft_store(client, store, draft_metadata(store, by))
    set_declined(ws, target, declined=True, action="publish")
    prefix = ["--workspace", str(root), "--output", "json", "craft"]
    result = runner.invoke(
        app,
        [
            *prefix,
            "publish",
            str(authoring),
            "--store",
            str(store),
            "--approved-revision",
            current_digest(authoring),
        ],
    )
    assert result.exit_code == 0, result.output
    published = json.loads(result.stdout)
    header, body, _ = split_craft_document((authoring / "CRAFT.md").read_bytes())
    metadata = yaml.safe_load(header)
    metadata["provenance"].append(
        {
            **metadata["provenance"][-1],
            "action": "revised",
            "by": by,
            "at": "2026-11-04T17:30:00.000Z",
            "parent": published["revision"],
        }
    )
    (authoring / "CRAFT.md").write_bytes(
        b"---\n" + json.dumps(metadata).encode() + b"\n---\n" + body.encode() + b"\nA private edit.\n"
    )
    (authoring / "craft_manifest.json").unlink()
    result = runner.invoke(
        app,
        [
            *prefix,
            "update",
            f"{store}#{ID}",
            "--path",
            str(authoring),
            "--approved-revision",
            current_digest(authoring),
            "--expected-index-digest",
            published["index_digest"],
        ],
    )
    assert result.exit_code == 0, result.output
    assert ws.vault.declines_fs_provider().list(action="publish")


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_publication_selects_one_backend_by_destination_scheme(mutation_workspace, matches):
    root, authoring = mutation_workspace
    audit(mutation_workspace)
    capture = configure(root, "publish")
    config = yaml.safe_load((config_file(root, "servers.yml")).read_text())
    entry = config["servers"]["github"]
    config["servers"] = {"unrelated": {"uri_prefixes": ["csp+demo://"], "command": ["never-run"]}}
    config["servers"].update({f"company-{i}": entry for i in range(matches)})
    write_config(root, "servers.yml", yaml.safe_dump(config))
    result = runner.invoke(
        app,
        [
            "--workspace",
            str(root),
            "--user-uri",
            "github.com/alice",
            "--output",
            "json",
            "craft",
            "publish",
            str(authoring),
            "--store",
            "csp+https://github.com/alice/store",
            "--approved-revision",
            current_digest(authoring),
        ],
    )
    if matches == 1:
        assert result.exit_code == 0, result.output
        assert len([r for r in records(capture) if r["request"]["method"] == method("publish")]) == 1
    else:
        assert result.exit_code == 1, result.output
        expected = "overlapping scopes" if matches == 2 else "no matching trusted registration"
        assert expected in result.output
        assert records(capture) == []


def test_authoring_without_manifest_preserves_exact_document_bytes(mutation_workspace):
    root, authoring = mutation_workspace
    (authoring / "craft_manifest.json").unlink()
    document = (authoring / "CRAFT.md").read_bytes()
    result, capture = invoke(mutation_workspace, "publish")
    assert result.exit_code == 0, result.output
    state = records(capture)[-1]
    files = state["files"]
    assert [base64.b64decode(data) for path, data in files.items() if path.endswith("/CRAFT.md")] == [document]


@pytest.mark.parametrize("selector", ["team", None])
def test_configured_destination_alias_and_default(mutation_workspace, selector):
    root, _ = mutation_workspace
    audit(mutation_workspace)
    capture = configure(root, "publish")
    for args in (
        ["destinations", "add", "csp+https://github.com/alice/store", "--alias", "team"],
        ["destinations", "set-default", "team"],
    ):
        result = runner.invoke(app, ["--workspace", str(root), "store", *args])
        assert result.exit_code == 0, result.output
    args = [
        "--workspace",
        str(root),
        "--user-uri",
        "github.com/alice",
        "--output",
        "json",
        "craft",
        "publish",
        str(mutation_workspace[1]),
        "--approved-revision",
        current_digest(mutation_workspace[1]),
    ]
    if selector is not None:
        args.extend(["--store", selector])
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    mutations = [r for r in records(capture) if r["request"]["method"] == method("publish")]
    (mutation,) = mutations
    wire = mutation["response"]["result"]["craft"]
    assert json.loads(result.stdout) == {
        "revision": wire["index"]["default_revision_digest"],
        "index": {key: value for key, value in wire["index"].items() if key != "csp_spec"},
        "index_digest": wire["index_digest"],
        "browser_url": wire["browser_url"],
    }


@pytest.mark.parametrize("selector", ["team", "csp+https://github.com/alice/store"])
def test_source_only_destination_rejected_equally_before_rpc(mutation_workspace, selector):
    root, _ = mutation_workspace
    StoresFileSystemProvider(root / "vault" / "config").configure(
        StoreRegistration(StoreUri("csp+https://github.com/alice/store"), alias="team", source=True)
    )
    result, capture = invoke(mutation_workspace, "publish", "--store", selector)

    assert result.exit_code == 1, result.output
    assert "not a publishing destination" in result.output
    assert records(capture) == []


def test_unknown_store_alias_fails_before_rpc(mutation_workspace):
    result, capture = invoke(mutation_workspace, "publish", "--store", "missing")

    assert result.exit_code == 1, result.output
    assert "known alias from stores.yml or a valid StoreUri" in result.output
    assert records(capture) == []


def test_unaudited_revision_is_refused_before_rpc(mutation_workspace):
    result, capture = invoke(mutation_workspace, "publish", audited=False)
    assert result.exit_code == 1, result.output
    assert f"csp craft audit {mutation_workspace[1]}" in result.output
    assert records(capture) == []


def test_blocked_audit_is_refused_before_rpc(mutation_workspace):
    audit(mutation_workspace, cleared=False)
    result, capture = invoke(mutation_workspace, "publish", audited=False)
    assert result.exit_code == 1, result.output
    assert "Leaks a hostname" in result.output
    assert records(capture) == []


def test_audit_of_another_revision_does_not_clear_edited_bytes(mutation_workspace):
    audit(mutation_workspace)
    (mutation_workspace[1] / "craft_manifest.json").unlink()
    with (mutation_workspace[1] / "CRAFT.md").open("ab") as file:
        file.write(b"\nEdited after the audit.\n")
    result, capture = invoke(mutation_workspace, "publish", audited=False)
    assert result.exit_code == 1, result.output
    assert "Audit required" in result.output
    assert records(capture) == []
