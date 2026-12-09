"""Show a verified, audited craft: select its files, report its preferences, record the delivery."""

from __future__ import annotations

from typing import Any, Literal

from csp_sdk.client import FetchedCraft
from csp_sdk.model import CraftUri, Preference
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, join_craft_document
from csp_sdk.model.errors import CspError
from csp_sdk.model.preferences import render_preferences
from csp_sdk.model.revision import CraftContent, File
from csp_sdk.rpc.wire import inline_text
from pydantic import BaseModel, Field

from csp.formats.events import CallerContext
from csp.workflow.preferences import requests_secret
from csp.workflow.unknown_fields import unknown_fields_warning
from csp.workspace import Workspace

ShowStatus = Literal["ready", "preview", "preferences_required"]


class CraftShow(BaseModel):
    """Content, preference status, and file inventory returned by show."""

    name: str
    revision: str
    status: ShowStatus = "ready"
    authors: tuple[str, ...]
    revision_author: str
    store_publisher: str
    upstream_revision: str | None = None
    description: str = ""
    craft_text: str = ""
    files: list[dict[str, str]] = Field(default_factory=list)
    preferences: list[dict[str, Any]] = Field(default_factory=list)
    asset_paths: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def show_craft(
    ws: Workspace,
    craft: FetchedCraft[CraftContent],
    files: list[str],
    *,
    preview: bool = False,
    local_binary_paths: bool = False,
) -> CraftShow:
    """Build the delivery for a craft that is already verified and audited.

    Without *files* the entrypoint text and preferences are delivered. With *files*
    only those manifest files are. A usable entrypoint needs confirmed values for
    every referenced preference. A preview shows the verified, unsubstituted text.
    """
    revision = craft.revision
    index = craft.latest_index
    publication = index.revisions[revision.digest]
    working_files = revision.materialize()
    selected: list[File] = []
    status: ShowStatus = "preview" if preview else "ready"
    entrypoint = not files or CRAFT_DOCUMENT_FILENAME in files
    preferences: list[dict[str, Any]] = []
    warnings = unknown_fields_warning(revision.metadata, f"in {CRAFT_DOCUMENT_FILENAME} not shown")
    body = revision.text
    if entrypoint and not preview:
        declared = [Preference.model_validate(item) for item in revision.metadata.document().get("preferences", [])]
        acquisitions = {item.key: item.acquire for item in declared if not requests_secret(item.key, item.acquire)}
        try:
            saved = (
                ws.vault.craft_state_fs_provider().read_preferences(craft.canonical_uri, acquisitions=acquisitions)
                if acquisitions
                else {}
            )
        except (ValueError, CspError) as exc:
            saved = {}
            warnings.append(str(exc))
        preferences = [
            {"key": item.key, "value": saved.get(item.key), "acquire": item.acquire}
            if item.key in acquisitions
            else {"key": item.key, "value": None, "blocked": True}
            for item in declared
        ]
        warnings.extend(
            f"Preference {item['key']} asks for a credential or secret" for item in preferences if item.get("blocked")
        )
        rendered = render_preferences(body, declared, saved)
        if rendered.ok:
            body = rendered.rendered
        else:
            status = "preferences_required"
            body = ""
    for path in files:
        if path == CRAFT_DOCUMENT_FILENAME:
            if status != "preferences_required":
                known = join_craft_document(revision.metadata.known_document(), body)
                selected.append(File(CRAFT_DOCUMENT_FILENAME, known))
            continue
        try:
            selected.append(working_files.get(path))
        except Exception as exc:
            raise ValueError(f"{path} is not listed in the revision manifest") from exc

    shown_files = []
    for file in selected:
        text = inline_text(file.path, file.content) if local_binary_paths else file.content.decode("utf-8", "replace")
        if text is None:
            directory = ws.fetched_fs_provider().revision_dir(index.id, revision.digest)
            shown_files.append({"path": file.path, "local_path": str(directory / file.path)})
        else:
            shown_files.append({"path": file.path, "text": text})

    return CraftShow(
        name=revision.metadata.name,
        revision=revision.digest,
        status=status,
        authors=revision.metadata.authors,
        revision_author=revision.metadata.revision_author,
        store_publisher=publication.by,
        upstream_revision=str(publication.source) if publication.source is not None else None,
        description=revision.metadata.description if entrypoint else "",
        craft_text=body if not files else "",
        files=shown_files,
        preferences=preferences,
        asset_paths=[path for path in revision.manifest.files if path != CRAFT_DOCUMENT_FILENAME],
        warnings=warnings,
    )


def record_delivery(
    ws: Workspace,
    uri: CraftUri,
    craft: FetchedCraft[CraftContent],
    files: list[str],
    *,
    status: ShowStatus,
    context: CallerContext | None = None,
) -> None:
    """Record a craft load for the exact revision when the entrypoint was delivered.

    The entrypoint is delivered when no files were requested or ``CRAFT.md`` was.
    Call this only after the result has reached the caller, so a failed delivery counts nothing.
    """
    if status == "ready" and (not files or CRAFT_DOCUMENT_FILENAME in files):
        ws.events.record_craft_load(CraftUri(uri.store, uri.id, craft.revision.digest), context=context)
