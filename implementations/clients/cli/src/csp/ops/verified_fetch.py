"""Fetch verified entrypoint content and materialize requested supporting files."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from csp_sdk.backend import stored_data
from csp_sdk.errors import (
    DeletedError,
    InvalidParameterError,
    InvalidStoredDataError,
    OperationError,
    ProtocolError,
    Resource,
    ResourceKind,
    UnsupportedRpcVersionError,
)
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import exact_store

from csp.ops.backend_connection import connect_backends, serves_store
from csp.ops.results import BackendFailure

if TYPE_CHECKING:
    from collections.abc import Mapping

    from csp_sdk.client.client import FetchedCraft
    from csp_sdk.model.identity import CraftUri, StoreUri, UserUri
    from csp_sdk.model.revision import CraftContent

    from csp.formats.servers import ServerDef

DEFAULT_TIMEOUT = 60.0


class LocalRevisions(Protocol):
    """Read access to previously materialized revision bytes."""

    def read_file(self, craft_id: str, digest: str, path: str, *, maximum: int) -> bytes | None:
        """Return the materialized bytes at *path*, or ``None`` when not yet fetched."""

    def discard(self, craft_id: str, digest: str | None = None) -> None:
        """Remove a deleted revision's copy, or every materialized revision of a deleted craft."""


@dataclass
class VerifiedFetchReport:
    """Backend-verified content, requested files and current lifecycle state."""

    uri: "CraftUri"
    server: str | None = None
    craft: "FetchedCraft[CraftContent] | None" = None
    inventory: tuple[str, ...] = ()
    errors: list[BackendFailure] = field(default_factory=list)


def verified_fetch(
    servers: "dict[str, ServerDef]",
    uri: "CraftUri",
    *,
    state_root: Path,
    fetched: LocalRevisions,
    files: "list[str] | None" = None,
    timeout: float = DEFAULT_TIMEOUT,
    trusted_stores: "tuple[StoreUri, ...]" = (),
    store_users: "Mapping[StoreUri, UserUri] | None" = None,
) -> VerifiedFetchReport:
    """Fetch *uri* from the server registered for its store URI.

    The SDK validates backend-verified projections and current publication state.
    Guide-only reads use the entrypoint projection. Any other selection retrieves
    all original files at the selected pin, using verified cached bytes when available.
    """
    from csp_sdk.client.state import FileIndexState
    from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
    from csp_sdk.model.documents import MAX_FILE_BYTES
    from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, digest

    report = VerifiedFetchReport(uri)
    state = FileIndexState(state_root)

    def cached_file(pinned: "CraftUri", path: str, maximum: int) -> bytes | None:
        assert pinned.digest is not None
        control = path in {CRAFT_DOCUMENT_FILENAME, CRAFT_MANIFEST_FILENAME}
        try:
            # A projected control file can have different serialization from the original.
            data = fetched.read_file(pinned.id, pinned.digest, path, maximum=MAX_FILE_BYTES if control else maximum)
            if data is not None and control:
                expected = pinned.digest if path == CRAFT_MANIFEST_FILENAME else "sha256:" + manifest.files[path].sha256
                if digest(data) != expected:
                    return None
            return data
        except (OSError, ValueError) as exc:
            raise InvalidStoredDataError(
                "cannot read cached revision file", resource=Resource(kind="file", path=path)
            ) from exc

    try:
        try:
            names = [name for name, entry in servers.items() if serves_store(name, entry, uri.store)]
        except ValueError as exc:
            raise InvalidParameterError(str(exc)) from exc
        if len(names) == 1:
            report.server = names[0]
        with connect_backends(
            servers, state, stores=(uri.store,), timeout=timeout, trusted_stores=trusted_stores, store_users=store_users
        ) as client:
            with stored_data():
                craft = client.fetch_content(uri)
                manifest = craft.revision.manifest
                requested = set(files or ())
                if requested - {CRAFT_DOCUMENT_FILENAME}:
                    inventory = {*manifest.files, CRAFT_MANIFEST_FILENAME}
                    if not requested <= inventory:
                        raise InvalidParameterError("requested file is absent from the integrity manifest")
                    pinned = replace(craft.uri, digest=craft.revision.digest)
                    complete = client.fetch_content(pinned, files=tuple(sorted(inventory)), cached_file=cached_file)
                    craft = replace(complete, uri=craft.uri)
    except OperationError as exc:
        if isinstance(exc, UnsupportedRpcVersionError):
            state.mark_incompatible(replace(uri, store=exact_store(uri.store), digest=None))
        if isinstance(exc, DeletedError):
            revision = exc.resource is not None and exc.resource.kind == ResourceKind.REVISION
            fetched.discard(uri.id, uri.digest if revision else None)
        report.errors.append(BackendFailure(report.server or "-", exc, uri.store))
        return report
    except CspError as exc:
        error = ProtocolError("backend response failed validation")
        error.__cause__ = exc
        report.errors.append(BackendFailure(report.server or "-", error, uri.store))
        return report

    report.inventory = tuple(craft.revision.manifest.files)
    report.uri = craft.uri
    report.craft = craft
    return report
