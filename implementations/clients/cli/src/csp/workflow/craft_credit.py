"""Credit for the crafts used in the current agent turn."""

from __future__ import annotations

import logging

from csp_sdk.client.state import FileIndexState
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.metadata import CraftMetadata, parse_craft_document

from csp.ops.craft_credit import CraftCredit, credit_from_metadata
from csp.ops.turn import last_prompt_at
from csp.workspace import Workspace

_log = logging.getLogger(__name__)


def cached_metadata(ws: Workspace, uri: CraftUri) -> CraftMetadata | None:
    """Read SDK metadata previously materialized for this use, without network access."""
    fetched = ws.fetched_fs_provider()
    index = FileIndexState(fetched.directory / "index").get(uri.store, uri.id)
    digest = uri.digest
    if digest is None:
        if index is None:
            return None
        digest = index.default_revision_digest
    raw = fetched.read_file(uri.id, digest, CRAFT_DOCUMENT_FILENAME)
    if raw is None:
        return None
    metadata = parse_craft_document(raw)
    if metadata.id != uri.id:
        raise ValueError("cached Craft identity differs from the requested Craft")
    return metadata


def credit_for_use(ws: Workspace, used: str) -> CraftCredit:
    """Credit only previously verified local bytes, with no network I/O."""
    try:
        if "#" in used:
            uri = CraftUri.parse(used)
            fetched = ws.fetched_fs_provider()
            if FileIndexState(fetched.directory / "index").get(uri.store, uri.id) is None:
                return CraftCredit(name=uri.id)
            metadata = cached_metadata(ws, uri)
            if metadata is None:
                return CraftCredit(name=uri.id)
            store = None if uri.store == ws.draft_store_fs_provider().uri() else uri.store
            return credit_from_metadata(metadata, store)
        return CraftCredit(name=used)
    except (CspError, ValueError, OSError):
        _log.debug("could not read craft %s for credit", used, exc_info=True)
        return CraftCredit(name=used)


def turn_credits(ws: Workspace, session_id: str, transcript_text: str) -> list[CraftCredit]:
    """Credit each craft *session_id* used since the latest user prompt in *transcript_text*.

    Without a prompt in the transcript the turn's start is unknown, so nothing is
    credited rather than crediting crafts from earlier turns.
    """
    since = last_prompt_at(transcript_text)
    if since is None or not session_id:
        return []
    used: list[str] = []
    for record in ws.events.load("csp.craft.loaded"):
        if (
            record.attributes.craft_uri is not None
            and record.attributes.conversation_id == session_id
            and record.timestamp[:19] >= since
            and record.attributes.craft_uri not in used
        ):
            used.append(record.attributes.craft_uri)
    return [credit_for_use(ws, name) for name in used]
