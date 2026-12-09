"""An audit verdict clears publication only to the stores its working copy was prepared for."""

import json
from unittest.mock import patch

import pytest

from csp.cli import app
from csp.formats.sharing import SharingConditions
from csp.testing.auditors import record_audit
from csp.workspace import Workspace
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.fixtures.craft_rpc_peer import STORE
from tests.rpc_helpers import (
    REVISION,
    MutationWorkspace,
    audit,
    invoke,
    method,
    records,
    runner,
    store_conditions,
    write_revision,
)

OTHER_STORE = "csp+https://github.com/alice/other"


def _audit_cmd(root, folder):  # noqa: ANN001, ANN202
    from csp.workflow.security_auditor import AuditAgentResponse

    with patch(
        "csp.workflow.security_auditor.run_audit_agent",
        side_effect=lambda path, collected, **_: AuditAgentResponse(cleared=True, error=None),
    ):
        return runner.invoke(app, ["--workspace", str(root), "--output", "json", "craft", "audit", str(folder)])


def _record(workspace: MutationWorkspace, destinations: dict[str, SharingConditions]) -> None:
    candidate = audit(workspace)
    record_audit(workspace.root, candidate, destinations=destinations, context="publication")


def _sent(capture, operation: str) -> list[dict]:  # noqa: ANN001
    return [entry for entry in records(capture) if entry["request"]["method"] == method(operation)]


def test_auditing_a_prepared_copy_records_its_destinations(mutation_workspace: MutationWorkspace) -> None:
    root, copy = mutation_workspace
    result = _audit_cmd(root, copy)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["destinations"] == [STORE]
    record = (
        Workspace(root=root)
        .vault.craft_state_fs_provider()
        .read_audit_record(REVISION.metadata.id, REVISION.digest.removeprefix("sha256:"), context="publication")
    )
    assert record is not None
    assert record.destinations == {STORE: store_conditions()}


def test_the_audit_agent_receives_the_prepared_destinations(mutation_workspace: MutationWorkspace) -> None:
    from csp.workflow.security_auditor import AuditAgentResponse

    root, copy = mutation_workspace
    received = []

    def agent(path, collected, *, destinations=None):  # noqa: ANN001, ANN202
        received.append(destinations)
        return AuditAgentResponse(cleared=True, error=None)

    with patch("csp.workflow.security_auditor.run_audit_agent", side_effect=agent):
        result = runner.invoke(app, ["--workspace", str(root), "--output", "json", "craft", "audit", str(copy)])
    assert result.exit_code == 0, result.output
    assert received == [{STORE: store_conditions()}]


def test_auditing_an_edited_prepared_copy_records_no_destination(mutation_workspace: MutationWorkspace) -> None:
    root, copy = mutation_workspace
    (copy / "craft_manifest.json").unlink()
    with (copy / "CRAFT.md").open("ab") as file:
        file.write(b"\nEdited after cleaning.\n")
    result = _audit_cmd(root, copy)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["destinations"] == []


def test_auditing_a_plain_folder_records_no_destination(mutation_workspace: MutationWorkspace) -> None:
    root, _ = mutation_workspace
    folder = root / "plain"
    write_revision(folder, REVISION)
    result = _audit_cmd(root, folder)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["destinations"] == []


def test_a_plain_folder_cannot_be_published_to_a_store(mutation_workspace: MutationWorkspace) -> None:
    root, _ = mutation_workspace
    folder = root / "plain"
    write_revision(folder, REVISION)
    record_audit(root, read_revision(folder), destinations={STORE: store_conditions()}, context="publication")
    plain = MutationWorkspace(root, folder)
    result, capture = invoke(plain, "publish", audited=False)
    assert result.exit_code == 1, result.output
    assert f"not audited for {STORE}" in result.output
    assert f"csp craft clean <CraftUri> --store {STORE}" in result.output
    assert _sent(capture, "publish") == []


@pytest.mark.parametrize(
    "destinations",
    [
        pytest.param({}, id="no-destination"),
        pytest.param({OTHER_STORE: "conditions"}, id="other-store"),
        pytest.param({STORE: "changed"}, id="changed-conditions"),
    ],
)
@pytest.mark.parametrize("operation", ["publish", "update"])
def test_a_verdict_not_bound_to_the_destination_blocks_the_write(
    mutation_workspace: MutationWorkspace, operation: str, destinations: dict[str, str]
) -> None:
    if operation == "update":
        from tests.fixtures.craft_rpc_peer import revision

        write_revision(mutation_workspace.authoring, revision(revised=True))
    changed = SharingConditions(
        store_metadata_digest="sha256:" + "f" * 64, store_audience=store_conditions().store_audience
    )
    bound = {store: changed if value == "changed" else store_conditions() for store, value in destinations.items()}
    _record(mutation_workspace, bound)
    result, capture = invoke(mutation_workspace, operation, audited=False)
    assert result.exit_code == 1, result.output
    assert f"the recorded audit does not cover {STORE}" in result.output
    assert _sent(capture, operation) == []


def test_a_verdict_bound_to_the_destination_allows_the_write(mutation_workspace: MutationWorkspace) -> None:
    _record(mutation_workspace, {STORE: store_conditions()})
    result, capture = invoke(mutation_workspace, "publish", audited=False)
    assert result.exit_code == 0, result.output
    assert len(_sent(capture, "publish")) == 1
