"""Validation of local authoring files and published revisions."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from csp_sdk.errors import InvalidStoredDataError, OperationError, describe
from csp_sdk.model.documents import MAX_FILE_BYTES, load
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.metadata import CraftMetadata, parse_craft_document
from csp_sdk.model.store import validate_store
from csp_sdk.toolbox.file_store import FileStoreReader
from pydantic import ValidationError

from csp.formats.preferences import parse_preferences
from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider, parse_saved_preferences
from csp.workspace.providers.craft_submission_fs import read_revision
from csp.workspace.providers.validation_store_fs import ValidationStoreFiles, file_store_path

Status = Literal["valid", "invalid", "incomplete"]


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    field: str | None = None
    path: str | None = None


@dataclass
class ValidationResult:
    input: str
    type: str | None
    status: Status = "valid"
    issues: list[Issue] = field(default_factory=list)


def failure(target: str, document_type: str | None, exc: Exception) -> ValidationResult:
    """Keep located SDK findings without serializing offending input values."""
    if isinstance(exc, CspError):
        cause = exc.__cause__
        if isinstance(cause, ValidationError):
            issues = [
                Issue(
                    error["type"],
                    error["msg"],
                    field=".".join(str(part) for part in error["loc"]),
                    path=exc.path,
                )
                for error in cause.errors(include_input=False, include_context=False, include_url=False)
            ]
        else:
            document = {"craft": "CRAFT.md", "preferences": "preferences.yml", "store_metadata": "csp_store.json"}.get(
                document_type or ""
            )
            if document and "/" not in exc.path and not exc.path.endswith((".md", ".json", ".yml")):
                issues = [Issue(exc.code, exc.detail, field=exc.path, path=document)]
            else:
                issues = [Issue(exc.code, exc.detail, path=exc.path)]
        return ValidationResult(target, document_type, "invalid", issues)
    if isinstance(exc, OperationError):
        if isinstance(exc.__cause__, CspError):
            return failure(target, document_type, exc.__cause__)
        status: Status = "invalid" if isinstance(exc, InvalidStoredDataError) else "incomplete"
        return ValidationResult(target, document_type, status, [Issue(exc.code.value, describe(exc))])
    return ValidationResult(target, document_type, "incomplete", [Issue(type(exc).__name__, str(exc))])


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"expected a regular file: {path}")
    with path.open("rb") as stream:
        return stream.read(MAX_FILE_BYTES + 1)


def _validate_workspace_preferences(
    store: StoreUri, metadata: CraftMetadata, state: CraftStateFileSystemProvider
) -> Iterator[ValidationResult]:
    uri = CraftUri(store, metadata.id)
    target = str(state.preferences_path(uri))
    try:
        raw = state.read_preferences_bytes(uri)
        if raw is None:
            return
        parse_saved_preferences(raw, keys=(p["key"] for p in metadata.document().get("preferences", [])))
    except (CspError, OSError, ValueError) as exc:
        yield failure(target, "preferences", exc)
    else:
        yield ValidationResult(target, "preferences")


def validate_local(path: Path) -> Iterator[ValidationResult]:
    """Check local authoring files and their accompanying preferences."""
    target = str(path)
    document_type = {"CRAFT.md": "craft", "preferences.yml": "preferences", "csp_store.json": "store_metadata"}.get(
        path.name
    )
    metadata: CraftMetadata | None = None
    try:
        if path.is_dir():
            document_type = "craft"
            metadata = parse_craft_document(_read(path / "CRAFT.md"))
            metadata = read_revision(path, exclude=("preferences.yml",)).metadata
        elif path.name == "CRAFT.md":
            metadata = parse_craft_document(_read(path))
        elif path.name == "preferences.yml":
            document = path.with_name("CRAFT.md")
            if document.exists():
                metadata = parse_craft_document(_read(document))
            parse_preferences(
                _read(path),
                keys=(p["key"] for p in metadata.document().get("preferences", [])) if metadata else None,
            )
        elif path.name == "csp_store.json":
            raw = _read(path)
            data = load(raw, path.name)
            validate_store(raw, StoreUri(data.get("uri", "")))
        else:
            raise ValueError("expected CRAFT.md, preferences.yml, csp_store.json, or a Craft directory")
    except (CspError, OperationError, OSError, ValueError) as exc:
        yield failure(target, document_type, exc)
    else:
        yield ValidationResult(target, document_type)
    preferences = (path if path.is_dir() else path.parent) / "preferences.yml"
    if document_type == "craft" and (preferences.exists() or preferences.is_symlink()):
        if metadata is None:
            yield ValidationResult(
                str(preferences),
                "preferences",
                "incomplete",
                [
                    Issue("invalid_craft", "cannot check declarations until CRAFT.md is valid"),
                ],
            )
        else:
            try:
                parse_preferences(
                    _read(preferences), keys=(p["key"] for p in metadata.document().get("preferences", []))
                )
            except (CspError, OSError, ValueError) as exc:
                yield failure(str(preferences), "preferences", exc)
            else:
                yield ValidationResult(str(preferences), "preferences")


def validate_file_store(
    uri: StoreUri | CraftUri, *, state: CraftStateFileSystemProvider | None = None
) -> Iterator[ValidationResult]:
    """Validate stored bytes directly through the SDK, including revoked defaults."""
    store = uri.store if isinstance(uri, CraftUri) else uri
    target = str(uri)
    files: ValidationStoreFiles | None = None
    enumerating = False
    try:
        root = file_store_path(store)
        files = ValidationStoreFiles(root, uri.id if isinstance(uri, CraftUri) else None)
        reader = FileStoreReader(store, files.entries, files.read)
        reader.store_metadata()
        if isinstance(uri, CraftUri):
            index = reader.index(uri.id)
            if index is None:
                raise ValueError("Craft is not published in this store")
            revision = reader.revision(index, uri.digest or index.default_revision_digest)
            yield ValidationResult(target, "craft")
            if state is not None:
                yield from _validate_workspace_preferences(store, revision.metadata, state)
        else:
            yield ValidationResult(target, "store_metadata")
            enumerating = True
            indices = reader.indices()
            enumerating = False
            for index in indices.values():
                craft = CraftUri(store, index.id)
                try:
                    revision = reader.revision(index, index.default_revision_digest)
                except (CspError, OperationError, OSError, ValueError) as exc:
                    yield failure(str(craft), "craft", exc)
                else:
                    yield ValidationResult(str(craft), "craft")
                    if state is not None:
                        yield from _validate_workspace_preferences(store, revision.metadata, state)
    except (CspError, OperationError, OSError, ValueError) as exc:
        yield failure(target, "craft" if isinstance(uri, CraftUri) else "store_metadata", exc)
        if enumerating:
            yield ValidationResult(
                target, None, "incomplete", [Issue("incomplete_store", "could not enumerate every Craft")]
            )
    if files is not None:
        try:
            if not files.unchanged():
                raise OSError("store changed during validation; rerun against a stable store")
        except OSError as exc:
            yield failure(target, None, exc)
