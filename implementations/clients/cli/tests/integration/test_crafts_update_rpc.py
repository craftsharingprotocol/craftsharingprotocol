"""Exercise one CLI mutation through the real SDK and backend process."""

import base64
import json

import pytest
import yaml
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document

from tests.fixtures.craft_rpc_peer import revision
from tests.rpc_helpers import (
    ID,
    REVISION,
    invoke,
    records,
)


@pytest.mark.parametrize("target", [ID, revision(revised=True).digest])
def test_publishing_decline_blocks_updates_before_backend_io(mutation_workspace, target):
    from csp.workflow.declines import set_declined
    from csp.workspace import Workspace

    ws = Workspace(root=mutation_workspace[0])
    set_declined(ws, target, declined=True, action="publish", reason="Keep private")
    result, capture = invoke(mutation_workspace, "update")
    assert result.exit_code == 1, result.output
    assert "Keep private" in result.output
    assert records(capture) == []
    set_declined(ws, target, declined=False, action="publish")
    result, _ = invoke(mutation_workspace, "update")
    assert result.exit_code == 0, result.output


def test_authoring_without_manifest_preserves_the_exact_markdown_body(mutation_workspace):
    root, authoring = mutation_workspace
    (authoring / "craft_manifest.json").unlink()
    header, body, _ = split_craft_document((authoring / "CRAFT.md").read_bytes())
    metadata = yaml.safe_load(header)
    metadata["provenance"].append(
        {
            "action": "revised",
            "at": "2026-11-03T01:00:00.000Z",
            "by": "github.com/alice",
            "parent": REVISION.digest,
            "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
        }
    )
    (authoring / "CRAFT.md").write_text("---\n" + json.dumps(metadata) + "\n---\n" + body)
    result, capture = invoke(mutation_workspace, "update")
    assert result.exit_code == 0, result.output
    state = records(capture)[-1]
    files = state["files"]
    assert [
        base64.b64decode(data)
        for path, data in files.items()
        if path.endswith("/" + json.loads(result.stdout)["revision"].removeprefix("sha256:") + "/CRAFT.md")
    ] == [encode_craft_document(metadata, body)]


def test_unaudited_revision_is_refused_before_rpc(mutation_workspace):
    result, capture = invoke(mutation_workspace, "update", audited=False)
    assert result.exit_code == 1, result.output
    assert "Audit required" in result.output
    assert records(capture) == []
