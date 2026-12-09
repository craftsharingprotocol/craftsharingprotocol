"""Turn an authored folder into the revision that craft create publishes."""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from pathlib import Path

from csp_sdk.backend import MutationResult, submission
from csp_sdk.model import CraftUri
from csp_sdk.model.identity import new_craft_id
from csp_sdk.model.publication import utc_timestamp
from csp_sdk.model.revision import VerifiedRevision, complete_authored_revision

from csp.workflow.unknown_fields import unknown_fields_warning
from csp.workspace import Workspace
from csp.workspace.backend_connection import connect_store
from csp.workspace.providers.craft_submission_fs import read_files

CREATE_RECOVERY = (
    "The draft may already exist. Another create assigns a new Craft ID. "
    "Inspect the attempted Craft URI and digest before creating again."
)


def prepare_creation(ws: Workspace, path: Path, *, environment: Mapping[str, str]) -> tuple[CraftUri, VerifiedRevision]:
    """Complete an authored folder for this workspace's draft store."""
    store = ws.draft_store_fs_provider().uri()
    files = read_files(path)
    by = ws.identity.draft()
    with submission():
        revision = complete_authored_revision(
            files,
            identity=new_craft_id(),
            by=by,
            at=utc_timestamp(ws.clock.now()),
            environment=environment,
        )
    return CraftUri(store, revision.metadata.id), revision


def create_craft(
    ws: Workspace, path: Path, *, environment: Mapping[str, str], warn: Callable[[str], None] = warnings.warn
) -> MutationResult:
    """Create an authored candidate in the workspace's private draft store."""
    from csp.workflow.candidates import discard_created_candidate

    uri, revision = prepare_creation(ws, path, environment=environment)
    result = publish_creation(ws, uri, revision)
    for message in created_warnings(revision):
        warn(message)
    discard_created_candidate(ws, path, warn)
    return result


def publish_creation(ws: Workspace, uri: CraftUri, revision: VerifiedRevision) -> MutationResult:
    """Publish the identified draft and preserve its address on uncertain completion."""
    from csp.workflow.publication import publish_revision

    by = ws.identity.draft()
    with connect_store(ws, uri.store) as client:
        return publish_revision(client, uri, revision, by, None, retry_guidance=CREATE_RECOVERY)


def created_warnings(revision: VerifiedRevision) -> list[str]:
    return unknown_fields_warning(revision.metadata, "saved unchanged in the draft store")
