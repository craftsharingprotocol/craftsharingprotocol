"""Destination-aware cleaning of a draft or store craft into a working copy for selected stores."""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from csp_sdk.backend import StoreAudience
from csp_sdk.errors import MissingRequiredMethodError
from csp_sdk.model.craft_document import (
    CRAFT_DOCUMENT_FILENAME,
    encode_craft_document,
    join_craft_document,
    split_craft_document,
)
from csp_sdk.model.documents import load
from csp_sdk.model.identity import CraftUri, UserUri
from csp_sdk.model.identity import StoreUri as SdkStoreUri
from csp_sdk.model.metadata import check_history, check_kinds
from csp_sdk.model.preferences import is_resolved_value
from csp_sdk.model.publication import utc_timestamp
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    VerifiedRevision,
    build_authored_revision,
    check_publication,
    filter_for_destination,
    parse_manifest,
)
from pydantic import BaseModel, Field, ValidationError

from csp.formats.craft_state import PREFERENCES_FILE
from csp.formats.sharing import SharingConditions
from csp.ops.results import OpResult
from csp.store_uri import parse_store_input
from csp.workflow.isolated_agent import run_isolated
from csp.workflow.preferences import requests_secret
from csp.workflow.publication import require_active_draft
from csp.workflow.redaction import ALL_CATEGORIES, Redactor, restorable
from csp.workflow.unknown_fields import unknown_fields_warning
from csp.workspace import Workspace
from csp.workspace.backend_connection import connect_store as _connect
from csp.workspace.providers.craft_scratch_fs import CraftCopy, CraftScratchFileSystemProvider, Preparation
from csp.workspace.providers.craft_state_fs import (
    CraftStateFileSystemProvider,
    read_preferences_file,
    write_preferences_file,
)
from csp.workspace.providers.craft_submission_fs import read_files
from csp.workspace.store_registry import resolve_store_uri


class CleanFinding(BaseModel):
    """One unsafe literal or instruction handled by the clean agent."""

    file: str
    category: str
    action: str


class CleanDestination(BaseModel):
    """Backend-inspected destination passed unchanged to the clean agent."""

    store_uri: str
    name: str | None = None
    store_audience: StoreAudience | None = None
    metadata_digest: str = ""
    description: str = ""
    guidelines: str = ""
    tags: list[str] = Field(default_factory=list)


class CleanAgentResponse(BaseModel):
    """Structured clean-agent response extracted from the isolated runner."""

    success: bool
    craft_path: str | None = None
    questions: list[str] = Field(default_factory=list)
    findings: list[CleanFinding] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    error: str | None = None


CleanAgentRunner = Callable[[Path, list[CleanDestination], Path, str], CleanAgentResponse]

_FENCED_JSON = re.compile(r"```(?:json)?[ \t]*\n(.*?)\n[ \t]*```", re.DOTALL)


def _resolve_destinations(store_uris: list[str], ws: Workspace) -> list[CleanDestination]:
    destinations: list[CleanDestination] = []
    entries = ws.vault.stores_fs_provider().registrations()
    for value in store_uris:
        if ":" not in value and "/" in value:
            value = str(parse_store_input(value))
        store_uri = resolve_store_uri(value, entries)
        with _connect(ws, store_uri) as client:
            if client.store_resolver is None:
                raise MissingRequiredMethodError("server does not advertise stores/resolve")
            resolved = client.store_resolver.resolve(store_uri)
        metadata = json.loads(resolved.store_metadata)
        destinations.append(
            CleanDestination(
                store_uri=str(resolved.store_uri),
                name=metadata["name"],
                store_audience=resolved.store_audience,
                metadata_digest=resolved.store_metadata_digest,
                description=metadata.get("description", ""),
                guidelines=metadata.get("guidelines", ""),
                tags=metadata.get("tags", []),
            )
        )
    return list({item.store_uri: item for item in destinations}.values())


def _unwrap_prose_json(result: Any) -> Any:
    """Return the JSON object from a prose result that ends in a fenced block.

    Non-string results pass through. A string without a parseable fenced JSON
    object is returned unchanged so validation reports it.
    """
    if not isinstance(result, str):
        return result
    for block in reversed(_FENCED_JSON.findall(result)):
        try:
            payload = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return result


def run_clean_agent(
    craft_path: Path,
    destinations: list[CleanDestination],
    preferences_path: Path,
    context: str = "",
    *,
    workspace: Path | None = None,
) -> CleanAgentResponse:
    """Invoke the installed isolated clean agent and parse its structured response.

    *preferences_path* is a CLI-owned working copy of the craft's saved
    preferences, outside the craft folder; the agent reads and updates it there.
    """
    destination_json = json.dumps(
        [item.model_dump(by_alias=True, exclude_none=True) for item in destinations], separators=(",", ":")
    )
    result = run_isolated(
        "clean",
        add_dirs=[str(craft_path), str(preferences_path.parent)],
        prompt=(
            f"craft_path: {craft_path}\npreferences_path: {preferences_path}\ndestinations: {destination_json}\n"
            f"context: {json.dumps(context)}"
        ),
        workspace=workspace,
        allowed_tools=(
            # File permission checks only match Edit(path)/Read(path) rules. Read
            # rules best-effort cover Grep/Glob; Edit rules cover all file-editing
            # tools including Write. A single leading slash anchors at the
            # settings source (cwd), not the filesystem root — craft_path is
            # absolute, so it needs the double-slash form (//path) to actually
            # match; the single-slash form silently grants nothing under
            # --permission-mode dontAsk.
            f"Read(/{craft_path}/**),Edit(/{craft_path}/**),Read(/{preferences_path}),Edit(/{preferences_path})"
        ),
    )

    try:
        response = CleanAgentResponse.model_validate(_unwrap_prose_json(result))
    except ValidationError as exc:
        # See audit.py's identical comment: show a real slice of the raw
        # result rather than relying on Pydantic's own truncated repr.
        raw = str(result)[:2000]
        raise RuntimeError(f"invalid clean-agent response: {exc}\nraw result: {raw}") from exc
    if not response.success:
        raise RuntimeError(response.error or "clean agent reported failure")
    return response


class SnapshotResult(OpResult):
    """A draft or store revision cleaned for every destination and staged to audit and publish.

    A draft carries ``draft_uri`` and ``draft_index_digest`` for retiring it. A copy
    from another store carries its pinned ``source_uri``.
    """

    craft_path: str
    revision: str
    destinations: list[CleanDestination]
    draft_uri: str | None = None
    draft_index_digest: str | None = None
    source_uri: str | None = None
    findings: list[CleanFinding] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


_FIXED_FIELDS = ("csp_spec", "id", "name", "provenance")


def prepare_snapshot(
    craft_uri: CraftUri,
    stores: list[str],
    ws: Workspace,
    *,
    environment: Mapping[str, str],
    context: str = "",
    run_agent: CleanAgentRunner | None = None,
    revision_path: Path | None = None,
    replace_pending: bool = False,
) -> SnapshotResult:
    """Stage the revision at *craft_uri*, cleaned for *stores*, as the revision to audit and publish.

    *craft_uri* is an unpinned draft, or a craft in another store to copy, pinned or not.
    The source is never changed. Its exact files are fetched through its backend and
    copied to a working copy that the clean agent edits. Entries the destination may not
    receive are removed. When cleaning changes any file, a ``revised`` event by the
    publisher, with the source revision as its parent, is appended. A copy with no
    change keeps the exact bytes and digest of its source and records no event.
    A draft is the exception. Its history is private, so its first publication replaces it
    with one ``created`` event by the destination's identity, which keeps the original time
    and environment, and appends nothing. Destinations that resolve to different identities
    cannot share one copy and are refused.
    Saved preference values are updated last.
    The agent never sees unknown top-level CRAFT.md fields; they are restored unchanged
    afterwards. Nor does it see the secret and private values that ``redaction`` matches in
    the copy, the saved preferences and *context*: it reads placeholders, and only the values
    every destination's readers may see are put back. Any failure removes the working copy.

    With *revision_path*, *craft_uri* is the pinned revision of a published craft that the
    folder was copied from and then edited. The folder supplies the starting files, the
    revision is the base: its digest is the ``revised`` event's parent, and a folder with
    no change from it is refused. Unknown top-level CRAFT.md fields come from the base,
    and an edit that adds or changes one is refused. The clean agent still sees the whole craft, because
    published content is not known to be safe for the destination's readers. A revision
    of a craft in a destination store is staged for that store alone and records no source.

    An edited draft is staged for the draft store alone, and only a draft is staged for it.
    The draft store has no other readers, so the clean agent does not run and no preference
    is saved.
    """
    revising = revision_path is not None
    is_draft = ws.is_draft_store(craft_uri.store)
    editing_draft = revising and is_draft
    if revising:
        if craft_uri.digest is None:
            raise ValueError("the base of an edited folder must be a pinned CraftUri")
    elif is_draft and craft_uri.digest is not None:
        raise ValueError("prepare a draft from its unpinned CraftUri")
    if not stores:
        raise ValueError("select at least one destination")
    destinations = _resolve_destinations(stores, ws)
    for destination in destinations:
        destination_uri = SdkStoreUri(destination.store_uri)
        to_drafts = ws.is_draft_store(destination_uri)
        if to_drafts and not editing_draft:
            raise ValueError("only an edited copy of a draft is cleaned for the draft store")
        if editing_draft and not to_drafts:
            raise ValueError(
                "an edited copy of a draft is cleaned for the draft store alone; "
                "share the draft by its CraftUri once it is updated"
            )
        if destination_uri == craft_uri.store and not revising:
            raise ValueError("the destination must be a store other than the source store")
    revises_own_store = revising and any(item.store_uri == str(craft_uri.store) for item in destinations)
    if revises_own_store and len(destinations) > 1:
        raise ValueError("an edit of a craft in its own store is cleaned for that store alone")
    publishers = {item.store_uri: ws.identity.resolve_for_store(SdkStoreUri(item.store_uri)) for item in destinations}
    from_draft = is_draft and not revising
    if from_draft:
        identities = sorted({str(identity) for identity in publishers.values()})
        if len(identities) > 1:
            raise ValueError(
                "the destinations resolve to different identities "
                f"({', '.join(f'{store}: {identity}' for store, identity in publishers.items())}); "
                "clean the draft for one destination at a time"
            )
        author = next(iter(publishers.values()))
    else:
        author = publishers[str(craft_uri.store)] if revises_own_store else ws.identity.draft()
    with _connect(ws, craft_uri.store) as client:
        fetched = client.fetch(craft_uri)
        if is_draft:
            require_active_draft(craft_uri, fetched.latest_index)
        original = fetched.for_use()
        draft_index_digest = fetched.latest_index.digest
    source = None if is_draft or revises_own_store else CraftUri(craft_uri.store, original.metadata.id, original.digest)
    declared = {
        path: record.media_type
        for path, record in parse_manifest(
            original.files.get(CRAFT_MANIFEST_FILENAME).content, original.digest
        ).files.items()
    }
    craft_id = original.metadata.id
    staging = ws.craft_scratch_fs_provider()
    preparation = Preparation(
        destinations={
            item.store_uri: SharingConditions(
                store_metadata_digest=item.metadata_digest, store_audience=item.store_audience
            )
            for item in destinations
        },
        source_uri=None if source is None else str(source),
    )
    original_bytes = {file.path: file for file in original.files.files if file.path != CRAFT_MANIFEST_FILENAME}
    current = original
    if revision_path is not None:
        current = _with_base_fields(_authored_revision(revision_path, original, declared), original, declared)
        current_bytes = {file.path: file for file in current.files.files if file.path != CRAFT_MANIFEST_FILENAME}
        if not _changed_paths(current_bytes, original_bytes):
            raise ValueError(f"{revision_path} has no changes from {craft_uri}")
    before, current_body = _frontmatter(current.files.get(CRAFT_DOCUMENT_FILENAME).content)
    agent_document = File(CRAFT_DOCUMENT_FILENAME, join_craft_document(current.metadata.known_document(), current_body))
    agent_files = [
        agent_document if file.path == CRAFT_DOCUMENT_FILENAME else file
        for file in current.files.files
        if file.path != CRAFT_MANIFEST_FILENAME
    ]
    edited_copy = staging.copy_at(revision_path) if revision_path is not None else None
    copy = staging.prepare(
        craft_id,
        agent_files,
        preparation,
        run=edited_copy.run if edited_copy is not None and edited_copy.craft_id == craft_id else None,
        replace_pending=replace_pending,
    )
    craft_path = copy.path
    try:
        state_provider = ws.vault.craft_state_fs_provider()
        save_preferences: Callable[[dict], None] | None = None
        if editing_draft:
            response = CleanAgentResponse(success=True, craft_path=str(craft_path))
        else:
            acquisitions = {
                item["key"]: item["acquire"]
                for item in before.get("preferences", [])
                if not requests_secret(item["key"], item["acquire"])
            }
            saved_prefs = state_provider.read_preferences(fetched.canonical_uri, acquisitions=acquisitions)
            redactor = Redactor()
            _redact_copy(staging, copy, redactor)
            with tempfile.TemporaryDirectory(prefix="csp-clean-") as tmp:
                preferences_path = Path(tmp) / PREFERENCES_FILE
                write_preferences_file(preferences_path, craft_id, redactor.redact_data(saved_prefs))
                response = (run_agent or partial(run_clean_agent, workspace=ws.root))(
                    craft_path, destinations, preferences_path, redactor.redact(context)
                )
                # Saved preferences stay on this machine, so every value the agent kept goes back.
                agent_prefs = redactor.restore_data(
                    read_preferences_file(preferences_path), where=PREFERENCES_FILE, categories=ALL_CATEGORIES
                )
            _restore_copy(
                staging,
                copy,
                redactor,
                restorable(None if item.store_audience is None else item.store_audience.scope for item in destinations),
            )
            save_preferences = partial(
                _save_preferences, state_provider, fetched.canonical_uri, saved_prefs, agent_prefs, before
            )
        if response.craft_path is None or Path(response.craft_path).resolve() != craft_path.resolve():
            raise RuntimeError(f"clean agent returned craft path {response.craft_path!r}; expected {str(craft_path)!r}")
        if not response.success:
            raise RuntimeError(response.error or "clean agent reported failure")
        if any(not question.strip() for question in response.questions):
            raise RuntimeError("clean agent returned a blank sharing question")
        if (craft_path / CRAFT_MANIFEST_FILENAME).exists():
            raise RuntimeError(f"clean agent created {CRAFT_MANIFEST_FILENAME}; only the CLI builds the manifest")
        fields, body = _frontmatter(staging.read_file(copy, CRAFT_DOCUMENT_FILENAME))
        fields = _restore_unknown_fields(fields, before, current.metadata.unknown_fields)
        changed = [key for key in _FIXED_FIELDS if fields.get(key) != before.get(key)]
        if changed:
            raise RuntimeError(f"clean agent changed {', '.join(changed)} in {CRAFT_DOCUMENT_FILENAME}")
        for destination in destinations:
            fields = filter_for_destination(fields, audience=destination.store_audience)
        edited = {file.path: file for file in read_files(craft_path).files}
        edited[CRAFT_DOCUMENT_FILENAME] = File(CRAFT_DOCUMENT_FILENAME, join_craft_document(fields, body))
        changed_files = _changed_paths(edited, original_bytes)
        attributed = from_draft and _attribute_creation(fields, author)
        if changed_files or attributed:
            if not from_draft:
                fields["provenance"] = [
                    *fields["provenance"],
                    _published_event(ws, author, original.digest, environment),
                ]
            staging.write_file(copy, CRAFT_DOCUMENT_FILENAME, encode_craft_document(fields, body))
            revision = build_authored_revision(read_files(craft_path), media_types=declared)
            if from_draft:
                check_kinds(original.metadata, revision.metadata)
            else:
                check_history(original.metadata, revision.metadata, original.digest)
        else:
            staging.write_file(copy, CRAFT_DOCUMENT_FILENAME, original.files.get(CRAFT_DOCUMENT_FILENAME).content)
            revision = original
        if revision.metadata.unknown_fields != current.metadata.unknown_fields:
            raise RuntimeError(f"clean agent added unknown metadata fields to {CRAFT_DOCUMENT_FILENAME}")
        for destination in destinations:
            check_publication(revision, audience=destination.store_audience)
        staging.write_file(copy, CRAFT_MANIFEST_FILENAME, revision.files.get(CRAFT_MANIFEST_FILENAME).content)
        if save_preferences is not None:
            save_preferences(fields)
        staging.record(
            copy, preparation.model_copy(update={"revision": revision.digest, "questions": response.questions})
        )
    except Exception:  # noqa: BLE001 - a partly cleaned copy must never be audited or published
        if edited_copy is not None and edited_copy.run.id == copy.run.id:
            staging.restore_files(copy, agent_files)
        else:
            staging.clear(copy)
        raise
    return SnapshotResult(
        success=True,
        message=f"Prepared {original.metadata.name} for {len(destinations)} destination(s)",
        craft_path=str(craft_path),
        revision=revision.digest,
        destinations=destinations,
        draft_uri=str(craft_uri) if is_draft and not revising else None,
        draft_index_digest=draft_index_digest if is_draft and not revising else None,
        source_uri=None if source is None else str(source),
        findings=response.findings,
        changed_files=changed_files,
        preferences=response.preferences,
        questions=response.questions,
        warnings=unknown_fields_warning(
            current.metadata,
            "kept unchanged; the clean agent did not see them and their audience cannot be checked",
        ),
    )


def _changed_paths(files: Mapping[str, File], base: Mapping[str, File]) -> list[str]:
    """Return every path added, removed or changed from *base* in bytes or executable state.

    CRAFT.md is compared by its metadata and body, so a rewrite that only reorders keys is no change.
    """
    return sorted(path for path in files.keys() | base.keys() if not _same_file(files.get(path), base.get(path)))


def _same_file(file: File | None, other: File | None) -> bool:
    if file is None or other is None or file.path != CRAFT_DOCUMENT_FILENAME:
        return file == other
    return file.executable == other.executable and _frontmatter(file.content) == _frontmatter(other.content)


def _authored_revision(folder: Path, base: VerifiedRevision, declared: Mapping[str, str]) -> VerifiedRevision:
    """Read your edited copy of *base* from *folder*, refusing the folder of another craft.

    A copied ``craft_manifest.json`` is ignored, since the CLI builds the manifest.
    """
    revision = build_authored_revision(read_files(folder, exclude=(CRAFT_MANIFEST_FILENAME,)), media_types=declared)
    if revision.metadata.id != base.metadata.id:
        raise ValueError(f"{folder} holds craft {revision.metadata.id}, not {base.metadata.id}")
    return revision


def _with_base_fields(
    edited: VerifiedRevision, base: VerifiedRevision, declared: Mapping[str, str]
) -> VerifiedRevision:
    """Give an edited copy of *base* the provenance and unknown top-level CRAFT.md fields of *base*.

    Clean prepares a staged copy in place and appends one ``revised`` event to the base's
    provenance, so the event an earlier clean of the same copy wrote is dropped. A working
    copy staged by ``csp craft stage`` holds only known fields, so the base revision supplies
    the rest. An edit that adds or changes an unknown field is refused.
    """
    base_fields, _ = _frontmatter(base.files.get(CRAFT_DOCUMENT_FILENAME).content)
    fields, body = _frontmatter(edited.files.get(CRAFT_DOCUMENT_FILENAME).content)
    unknown = base.metadata.unknown_fields
    for key in edited.metadata.unknown_fields:
        if key not in unknown or fields[key] != base_fields[key]:
            raise ValueError(f"the edited {CRAFT_DOCUMENT_FILENAME} changes unknown metadata field {key!r}")
    if not unknown and fields.get("provenance") == base_fields["provenance"]:
        return edited
    restored = _restore_unknown_fields(fields, base_fields, unknown)
    restored["provenance"] = base_fields["provenance"]
    document = File(CRAFT_DOCUMENT_FILENAME, join_craft_document(restored, body))
    files = [document if file.path == CRAFT_DOCUMENT_FILENAME else file for file in edited.files.files]
    return build_authored_revision(
        RevisionFiles(tuple(file for file in files if file.path != CRAFT_MANIFEST_FILENAME)), media_types=declared
    )


def _restore_unknown_fields(edited: dict[str, Any], original: dict[str, Any], unknown: tuple[str, ...]) -> dict:
    """Put the original unknown fields back in their original positions around the agent's edits."""
    result = {}
    for key, value in original.items():
        if key in unknown:
            result[key] = value
        elif key in edited:
            result[key] = edited[key]
    result.update((key, value) for key, value in edited.items() if key not in result)
    return result


def _redact_copy(staging: CraftScratchFileSystemProvider, copy: CraftCopy, redactor: Redactor) -> None:
    """Replace secret and private values in the working copy, so the clean agent never reads them."""
    for file in read_files(copy.path).files:
        if file.path == CRAFT_DOCUMENT_FILENAME:
            fields, body = _frontmatter(file.content)
            content = join_craft_document(redactor.redact_data(fields), redactor.redact(body))
        else:
            try:
                content = redactor.redact(file.content.decode("utf-8")).encode("utf-8")
            except UnicodeDecodeError:
                continue
        if content != file.content:
            staging.write_file(copy, file.path, content)


def _restore_copy(
    staging: CraftScratchFileSystemProvider, copy: CraftCopy, redactor: Redactor, audience_allows: frozenset[str]
) -> None:
    """Put back the redacted values the destinations' readers may see, and refuse any other placeholder left."""
    for file in read_files(copy.path).files:
        if file.path == CRAFT_DOCUMENT_FILENAME:
            fields, body = _frontmatter(file.content)
            restored = {
                field: redactor.restore_data(
                    value,
                    where=f"{CRAFT_DOCUMENT_FILENAME} {field}",
                    categories=_restorable_field(field, audience_allows),
                )
                for field, value in fields.items()
            }
            body = redactor.restore(body, where=CRAFT_DOCUMENT_FILENAME, categories=audience_allows)
            content = join_craft_document(restored, body)
        else:
            try:
                text = file.content.decode("utf-8")
            except UnicodeDecodeError:
                continue
            content = redactor.restore(text, where=file.path, categories=audience_allows).encode("utf-8")
        if content != file.content:
            staging.write_file(copy, file.path, content)


def _restorable_field(field: str, audience_allows: frozenset[str]) -> frozenset[str]:
    """Return the redacted categories that may be restored in the CRAFT.md frontmatter *field*.

    Fields only the CLI may change get every value back, since the agent may not edit them.
    ``preferences`` gets none, so ``acquire`` never reveals an original value. Every other
    field gets *audience_allows*, the categories every destination's readers may see.
    """
    if field in _FIXED_FIELDS:
        return ALL_CATEGORIES
    if field == "preferences":
        return frozenset()
    return audience_allows


def _frontmatter(document: bytes) -> tuple[dict[str, Any], str]:
    """Return a CRAFT.md frontmatter mapping in authored order, and its body."""
    header, body, _ = split_craft_document(document)
    return load(header, CRAFT_DOCUMENT_FILENAME, yaml_document=True), body


def _attribute_creation(fields: dict[str, Any], author: UserUri) -> bool:
    """Make *author* the creator and drop the draft's own revisions; report whether the history changed.

    A draft's history is private working state. Its edits belong to the created revision,
    so first publication keeps only that event, with its original time and environment.
    """
    created, *revised = fields["provenance"]
    attributed = {**created, "by": str(author)}
    fields["provenance"] = [attributed]
    return bool(revised) or attributed != created


def _published_event(ws: Workspace, author: UserUri, parent: str, environment: Mapping[str, str]) -> dict[str, Any]:
    """Return the ``revised`` event recording that the publisher derived this revision from its source."""
    return {
        "action": "revised",
        "at": utc_timestamp(ws.clock.now()),
        "by": str(author),
        "parent": parent,
        "environment": dict(environment),
    }


def _save_preferences(
    state_provider: CraftStateFileSystemProvider, uri: CraftUri, saved: dict, edited: dict, before: dict, after: dict
) -> None:
    """Keep newly suggested values as local authoring state awaiting confirmation."""
    declared = {item["key"]: item["acquire"] for item in after.get("preferences", [])}
    dropped = {item["key"] for item in before.get("preferences", [])} - declared.keys()
    suggestions = {
        key: value
        for key, value in edited.items()
        if key in declared
        and not requests_secret(key, declared[key])
        and is_resolved_value(value)
        and (key not in saved or saved[key] != value)
    }
    if suggestions or dropped:
        state_provider.write_preferences(uri, suggestions, discard=dropped)
