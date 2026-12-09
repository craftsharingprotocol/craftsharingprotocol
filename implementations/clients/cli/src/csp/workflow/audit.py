"""Shared audit gate: enforce a verdict recorded for a craft's current content before any save operation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from csp_sdk.client.client import FetchedCraft
from csp_sdk.model import CraftContent
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    Manifest,
    VerifiedRevision,
    digest,
    inspect_manifest,
    verify_metadata,
    verify_revision,
)
from pydantic import Field

from csp.formats.auditors import AuditorFinding, AuditorRegistry, AuditorRequest, AuditorResult, PipelineAuditRecord
from csp.formats.craft_state import AuditedFile
from csp.formats.sharing import SharingConditions
from csp.ops.results import OpResult
from csp.ops.verified_fetch import VerifiedFetchReport
from csp.workflow.auditors import PipelineVerdict, run_pipeline
from csp.workspace.backend_connection import connect_store
from csp.workspace.providers.craft_submission_fs import read_files, read_revision

if TYPE_CHECKING:
    from csp.workspace import Workspace


class AuditRequiredError(Exception):
    """Raised when the audit pipeline blocks a craft before its content is released."""


class AttributedFinding(AuditorFinding):
    """A finding with the auditor that reported it."""

    auditor: str


class AuditResult(OpResult):
    """Completed audit operation, distinct from its security verdict."""

    craft_path: str
    revision: str
    cleared: bool
    findings: list[AttributedFinding] = Field(default_factory=list)
    auditors: list[AuditorResult] = Field(default_factory=list)
    destinations: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class AuditConfig:
    """The auditor registry and the directory its commands run from."""

    registry: AuditorRegistry
    directory: Path


def audit_config(ws: Workspace) -> AuditConfig:
    """Load the auditor registry. Raises ``ValueError`` when it cannot be used."""
    provider = ws.auditors_fs_provider()
    try:
        registry = provider.load()
    except ValueError as exc:
        raise ValueError(f"{exc}. Run `csp init check` for the fix") from None
    return AuditConfig(registry, provider.path.parent)


def _blocking_message(record: PipelineAuditRecord) -> str:
    return "\n".join(f"{result.auditor}: {result.message or 'blocked'}" for result in record.auditors if result.blocks)


def _result(record: PipelineAuditRecord, craft_path: Path, revision: str) -> AuditResult:
    return AuditResult(
        success=True,
        message=_blocking_message(record),
        craft_path=str(craft_path),
        revision=revision,
        cleared=record.cleared,
        findings=[
            AttributedFinding(auditor=result.auditor, **finding.model_dump())
            for result in record.auditors
            for finding in result.findings
        ],
        auditors=record.auditors,
        destinations=sorted(record.destinations),
    )


def audit_craft(craft_path: Path, ws: Workspace) -> AuditResult:
    """Audit the files that would be published and record the verdict under their revision digest."""
    craft_path = craft_path.absolute()
    if craft_path.name == "CRAFT.md" and craft_path.is_file():
        craft_path = craft_path.parent
    config = audit_config(ws)
    revision = read_revision(craft_path, exclude=("preferences.yml",))
    expected = _manifest_files(inspect_manifest(revision.files.get(CRAFT_MANIFEST_FILENAME), revision.digest))
    preparation = ws.craft_scratch_fs_provider().preparation_for(craft_path)
    destinations = preparation.destinations if preparation and preparation.revision == revision.digest else {}
    with ws.fetched_fs_provider().stage(revision.files.files) as staged:
        record = _audit_staged(ws, config, staged, craft_path, expected, revision.digest, destinations)
    if read_revision(craft_path, exclude=("preferences.yml",)).digest != revision.digest:
        raise RuntimeError("craft changed while it was being audited; audit it again")
    ws.vault.craft_state_fs_provider().write_audit_record(
        revision.metadata.id, revision.digest.removeprefix("sha256:"), record, context="publication"
    )
    return _result(record, craft_path, revision.digest)


def audit_remote_craft(uri: CraftUri, ws: Workspace) -> AuditResult:
    """Force an audit of the complete verified revision before releasing it locally."""
    with connect_store(ws, uri.store) as client:
        craft = client.fetch(uri)
    return _audit_and_release(ws, craft, force_audit=True)


def _manifest_files(manifest: Manifest) -> dict[str, AuditedFile]:
    files = {path: AuditedFile(sha256=file.sha256, executable=file.executable) for path, file in manifest.files.items()}
    files[CRAFT_MANIFEST_FILENAME] = AuditedFile(sha256=manifest.digest.removeprefix("sha256:"), executable=False)
    return files


def require_cleared_audit(ws: Workspace, revision: VerifiedRevision, folder: Path) -> None:
    """Require one cleared snapshot matching every original file before publication."""
    audit_config(ws)
    state = ws.vault.craft_state_fs_provider()
    record = state.read_audit_record(
        revision.metadata.id, revision.digest.removeprefix("sha256:"), context="publication"
    )
    manifest = inspect_manifest(revision.files.get(CRAFT_MANIFEST_FILENAME), revision.digest)
    if record is None or record.audited_files != _manifest_files(manifest):
        raise ValueError(
            f"Audit required before publishing this revision: no audit of its exact files is recorded. "
            f"Run `csp craft audit {folder}` first."
        )

    if not record.cleared:
        raise ValueError(f"Publishing refused: the audit blocked this revision: {_blocking_message(record)}")


def require_audit_for_destination(
    ws: Workspace, revision: VerifiedRevision, store: StoreUri, conditions: SharingConditions | None
) -> None:
    """Require the audit to have run for *store* under the *conditions* its working copy was prepared for."""
    if ws.is_draft_store(store):
        return
    if conditions is None:
        raise ValueError(
            f"Publishing refused: this content was not audited for {store}. "
            f"Clean the craft with `csp craft clean <CraftUri> --store {store}`, then audit the working copy."
        )
    record = ws.vault.craft_state_fs_provider().read_audit_record(
        revision.metadata.id, revision.digest.removeprefix("sha256:"), context="publication"
    )
    if record is None or record.destinations.get(str(store)) != conditions:
        raise ValueError(
            f"Publishing refused: the recorded audit does not cover {store}. Audit this working copy again."
        )


def require_audited_fetch(ws: Workspace, report: VerifiedFetchReport) -> None:
    """Release verified content only after a local audit clears the candidate."""
    if report.craft is None:
        raise ValueError("cannot audit a failed fetch")
    result = _audit_and_release(ws, report.craft)
    if not result.cleared:
        raise AuditRequiredError(result.message or "blocked")


def _audit_and_release(
    ws: Workspace, craft: FetchedCraft[CraftContent | VerifiedRevision], *, force_audit: bool = False
) -> AuditResult:
    fetched = ws.fetched_fs_provider()
    state = ws.vault.craft_state_fs_provider()
    craft_id = craft.index.id
    revision_digest = craft.revision.digest
    digest_hex = revision_digest.removeprefix("sha256:")
    directory = fetched.revision_dir(craft_id, revision_digest)
    with fetched.lock(craft_id):
        config = audit_config(ws)
        revision = craft.for_use()
        if isinstance(revision, CraftContent) and revision.files.files:
            complete = verify_revision(revision.files, revision.digest)
            _, body, _ = split_craft_document(complete.files.get(CRAFT_DOCUMENT_FILENAME).content)
            if complete.metadata.document() != revision.metadata.document() or body != revision.text:
                raise ValueError("Craft entrypoint differs from the verified original")
            revision = complete
        if isinstance(revision, VerifiedRevision):
            proposed = revision.files
            manifest = inspect_manifest(proposed.get(CRAFT_MANIFEST_FILENAME), revision_digest)
        else:
            proposed = revision.materialize()
            manifest = revision.manifest
        files = {file.path: file for file in proposed.files}
        originals = _manifest_files(manifest)
        record = state.read_audit_record(craft_id, digest_hex, context="local")
        cached = {path: fetched.read_entry(craft_id, revision_digest, path) for path in files}
        if isinstance(revision, CraftContent) and record and record.cleared and record.audited_files == originals:
            for path, entry in cached.items():
                if entry and (original := _verified_cached_file(revision, path, entry.content)):
                    files[path] = original
        expected = (
            originals
            if isinstance(revision, VerifiedRevision)
            else {path: AuditedFile.from_file(file) for path, file in files.items()}
        )
        covered = record is not None and (
            record.audited_files == expected
            if isinstance(revision, VerifiedRevision)
            else all(record.audited_files.get(path) == file for path, file in expected.items())
        )
        reusable = record if covered and not force_audit else None
        to_release = sorted(path for path, file in files.items() if cached[path] != file)
        if reusable is not None and (not reusable.cleared or not to_release):
            verdict = reusable
        else:
            with fetched.stage(files.values()) as staged:
                verdict = reusable or _audit_staged(ws, config, staged, directory, expected, revision_digest, {})
                if verdict.cleared:
                    fetched.prepare_release(staged, files)
                    craft.for_use()
                if reusable is None and (verdict.cleared or record is None or not record.cleared or covered):
                    state.write_audit_record(craft_id, digest_hex, verdict, context="local")
                if verdict.cleared and to_release:
                    try:
                        fetched.release(directory, staged, to_release)
                    except OSError as exc:
                        raise OSError("could not release cleared fetched files") from exc

        return _result(verdict, directory, revision_digest)


def _verified_cached_file(revision: CraftContent, path: str, data: bytes) -> File | None:
    if path == CRAFT_MANIFEST_FILENAME:
        return File(path, data) if digest(data) == revision.digest else None
    file = File(path, data)
    try:
        metadata = verify_metadata(file, revision.manifest).metadata
        _, body, _ = split_craft_document(data)
        if metadata.document() != revision.metadata.document() or body != revision.text:
            return None
    except CspError:
        return None
    return file


def _staged_files(staged: Path) -> dict[str, AuditedFile]:
    files = read_files(staged)
    control = files.get(CRAFT_MANIFEST_FILENAME)
    manifest = inspect_manifest(control, digest(control.content))
    observed = {}
    for file in files.files:
        if file.executable or (file.path != CRAFT_MANIFEST_FILENAME and file.path not in manifest.files):
            raise RuntimeError("unexpected file or executable permission in audit staging")
        # Scratch files have execution disabled. The staged manifest declares the mode used on release.
        executable = file.path != CRAFT_MANIFEST_FILENAME and manifest.files[file.path].executable
        observed[file.path] = AuditedFile.from_file(File(file.path, file.content, executable))
    return observed


def _audit_staged(
    ws: Workspace,
    config: AuditConfig,
    staged: Path,
    directory: Path,
    expected: dict[str, AuditedFile],
    revision: str,
    destinations: Mapping[str, SharingConditions],
) -> PipelineAuditRecord:
    """Run every auditor on the staged selection. Auditor text names *directory*, never the staging path."""

    def display(text: str) -> str:
        return text.replace(str(staged), str(directory))

    def unchanged() -> None:
        if _staged_files(staged) != observed:
            raise RuntimeError("craft changed while it was being audited; audit it again")

    try:
        observed = _staged_files(staged)
        if observed != expected:
            raise RuntimeError("staged files differ from the selected audit candidate")
        request = AuditorRequest(
            schema_version=1,
            craft_path=str(staged),
            revision=revision,
            files=observed,
            destinations=dict(destinations),
        )
        verdict = run_pipeline(config.registry, config.directory, request, ws.auditor_runner(), unchanged)
    except (CspError, OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(display(str(exc))) from None
    results = tuple(
        result.model_copy(
            update={
                "message": display(result.message),
                "findings": [
                    finding.model_copy(update={"description": display(finding.description)})
                    for finding in result.findings
                ],
            }
        )
        for result in verdict.results
    )
    return PipelineVerdict(results).record(request)


def fetch_audited_content(
    ws: Workspace, uri: CraftUri, *, files: list[str] | None = None
) -> FetchedCraft[CraftContent]:
    from csp.ops.verified_fetch import verified_fetch

    fetched = ws.fetched_fs_provider()
    report = verified_fetch(
        ws.rpc_servers(drafts=ws.is_draft_store(uri.store)),
        uri,
        state_root=fetched.directory / "index",
        fetched=fetched,
        files=files,
        trusted_stores=tuple(item.uri for item in ws.vault.stores_fs_provider().registrations() if item.trusted),
        store_users=ws.identity.store_users(uri.store),
    )
    if report.craft is None:
        raise report.errors[0].error
    require_audited_fetch(ws, report)
    return report.craft
