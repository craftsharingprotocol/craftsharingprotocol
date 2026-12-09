"""Stage an editable working copy of a published or draft revision."""

from __future__ import annotations

from functools import partial
from typing import Any

from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, join_craft_document
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File
from pydantic import BaseModel, Field

from csp.workflow.audit import fetch_audited_content
from csp.workflow.publication import require_active_draft
from csp.workflow.unknown_fields import unknown_fields_warning
from csp.workspace import Workspace


class StagedRevision(BaseModel):
    """A working copy to edit, the revision it starts from, and that Craft's current index."""

    craft_path: str
    base: str
    index_digest: str
    index: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


def stage_revision(ws: Workspace, uri: CraftUri, *, replace: bool = False) -> StagedRevision:
    """Copy every file of the pinned revision *uri* into its craft's working folder.

    The revision is verified first. A published revision is also audited, because an agent
    edits the copy. A draft is the user's own content and is not audited, but a discarded
    or revoked draft is refused, as the fetched content reports it. The copy's CRAFT.md holds
    only known metadata fields. ``csp craft clean --path`` with this revision as ``--base``
    restores the unknown ones. Staging records no content delivery. An existing copy of the
    same craft is kept unless *replace* is set.
    """
    from csp.ops.verified_fetch import verified_fetch

    if uri.digest is None:
        raise ValueError("stage a pinned CraftUri: <store_uri>#<craft_id>@sha256:<digest>")
    is_draft = ws.is_draft_store(uri.store)
    staging = ws.craft_scratch_fs_provider()
    if not replace:
        staging.check_free(uri.id)

    fetched = ws.fetched_fs_provider()
    fetch = partial(
        verified_fetch,
        ws.rpc_servers(drafts=is_draft),
        uri,
        state_root=fetched.directory / "index",
        fetched=fetched,
        store_users=ws.identity.store_users(uri.store),
    )
    listing = fetch()
    if listing.craft is None:
        raise listing.errors[0].error
    if is_draft:
        report = fetch(files=list(listing.inventory))
        if report.craft is None:
            raise report.errors[0].error
        craft = report.craft
        require_active_draft(uri, craft.latest_index)
        craft.for_use()
    else:
        craft = fetch_audited_content(ws, uri, files=list(listing.inventory))
    revision = craft.revision
    document = File(CRAFT_DOCUMENT_FILENAME, join_craft_document(revision.metadata.known_document(), revision.text))
    files = [
        document if file.path == CRAFT_DOCUMENT_FILENAME else file
        for file in revision.materialize().files
        if file.path != CRAFT_MANIFEST_FILENAME
    ]
    index = craft.latest_index
    base = str(CraftUri(uri.store, index.id, revision.digest))
    copy = staging.stage(index.id, base, files, replace=replace)
    return StagedRevision(
        craft_path=str(copy.path),
        base=base,
        index_digest=index.digest,
        index=index.document(),
        warnings=unknown_fields_warning(
            revision.metadata, "held back from the working copy; clean --path restores them"
        ),
    )
