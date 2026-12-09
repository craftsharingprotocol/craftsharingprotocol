"""Trusted directory boundaries for local store addresses."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote_to_bytes

from csp_sdk.errors import ErrorReason, InvalidParameterError, Resource, ResourceKind
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreIdentity, StoreUri, exact_store
from csp_sdk.toolbox.file_store import check_storage_path


@dataclass(frozen=True)
class FileAddressing:
    """Route stores at or beneath explicitly configured local directories."""

    roots: tuple[Path, ...]
    store_identity: StoreIdentity = field(default_factory=lambda: exact_store, init=False, repr=False)
    schemes: frozenset[str] = field(default=frozenset({"csp+file"}), init=False)

    def __post_init__(self) -> None:
        if not self.roots or any(not root.is_absolute() or ".." in root.parts for root in self.roots):
            raise ValueError("file addressing requires canonical absolute directory roots")

    @property
    def scope(self) -> frozenset[str | StoreUri]:
        """Include each directory itself and its descendants with a path boundary."""
        return frozenset(
            item
            for root in self.roots
            for item in (StoreUri.from_path(root), str(StoreUri.from_path(root)).removesuffix("/") + "/")
        )

    def path(self, store: StoreUri) -> Path:
        """Decode one local address without resolving aliases or filesystem links."""
        value = str(store)
        if store.scheme != "csp+file":
            raise InvalidParameterError(
                "store scheme is outside this backend",
                reason=ErrorReason.BACKEND_SCOPE_MISMATCH,
                resource=Resource(kind=ResourceKind.STORE),
            )
        if not value.startswith("csp+file:///") or "%2F" in value or "%00" in value:
            raise InvalidParameterError(
                "unsupported file address; expected a local URI without encoded separators or NUL bytes",
                reason=ErrorReason.INVALID_STORE_URI,
                resource=Resource(kind=ResourceKind.STORE),
            )
        decoded = os.fsdecode(unquote_to_bytes(value.removeprefix("csp+file://")))
        try:
            if decoded != "/":
                check_storage_path(decoded.removeprefix("/"))
        except InvalidDataError as exc:
            raise InvalidParameterError(
                "expected a canonical absolute store path",
                reason=ErrorReason.INVALID_STORE_URI,
                resource=Resource(kind=ResourceKind.STORE),
            ) from exc
        path = Path(decoded)
        if not any(path == root or root in path.parents for root in self.roots):
            raise InvalidParameterError(
                "store is outside the configured directories",
                reason=ErrorReason.BACKEND_SCOPE_MISMATCH,
                resource=Resource(kind=ResourceKind.STORE),
            )
        return path

    def validate_store(self, store: StoreUri) -> None:
        """Reject addresses outside the configured filesystem boundary."""
        self.path(store)
