"""Consumer-owned index freshness. Persistent implementations can survive process restarts."""

import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import uuid4

from csp_sdk.backend.addressing import BackendAddressing
from csp_sdk.model import CraftIndex
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, exact_store
from csp_sdk.model.index import check_index_successor, parse_stored_index

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class IndexState(ABC):
    """Retain authoritative indices and reject rollback or rewritten history.

    Store arguments are verified canonical URIs.
    Custom implementations inherit session-local use observations. Persistent
    implementations must preserve those observations across restarts.
    """

    _observation_lock = RLock()

    @abstractmethod
    def accept(self, store: StoreUri, index: CraftIndex) -> None:
        """Accept a valid successor while preserving state on rejection."""

    @abstractmethod
    def get(self, store: StoreUri, identity: str) -> CraftIndex | None:
        """Return the newest accepted index for this store and Craft ID."""

    @abstractmethod
    def mark_deleted(self, store: StoreUri, identity: str) -> None:
        """Record that the store deleted this Craft. Deletion is terminal and survives later reads."""

    @abstractmethod
    def is_deleted(self, store: StoreUri, identity: str) -> bool:
        """Return whether this store is known to have deleted this Craft."""

    def accept_fetched(self, uri: CraftUri, index: CraftIndex, version_token: str | None) -> None:
        """Accept a verified fetch and clear the version holds it resolves."""
        with self._updating(uri):
            self.accept(uri.store, index)
            self._clear_incompatibility(uri, version_token)

    def mark_incompatible(self, uri: CraftUri) -> None:
        """Remember an incompatible online read of a previously accepted resource."""
        index = self.get(uri.store, uri.id)
        if index is not None and (uri.digest is None or uri.digest in index.revisions):
            with self._updating(uri):
                self._set_version_token(replace(uri, digest=None), uuid4().hex)
                self._mark(uri, "incompatible")

    def version_token(self, uri: CraftUri) -> str | None:
        """Capture the version observation for the Craft before starting a fetch."""
        return self._version_token(replace(uri, digest=None))

    def is_incompatible(self, uri: CraftUri) -> bool:
        """Return whether a version hold applies to this Craft or revision."""
        return self._marked(uri, "incompatible") or self._marked(replace(uri, digest=None), "incompatible")

    def mark_revision_deleted(self, uri: CraftUri) -> None:
        """Remember permanent deletion of the requested pin."""
        with self._updating(uri):
            self._mark(uri, "deleted")

    def is_revision_deleted(self, uri: CraftUri) -> bool:
        """Return whether the requested pin or its Craft was observed deleted."""
        return self.is_deleted(uri.store, uri.id) or self._marked(uri, "deleted")

    @cached_property
    def _observations(self) -> set[tuple[CraftUri, str]]:
        return set()

    @cached_property
    def _version_tokens(self) -> dict[CraftUri, str]:
        return {}

    @contextmanager
    def _updating(self, _uri: CraftUri, /) -> Iterator[None]:
        with self._observation_lock:
            yield

    def _mark(self, uri: CraftUri, observation: str) -> None:
        self._observations.add((uri, observation))

    def _marked(self, uri: CraftUri, observation: str) -> bool:
        return (uri, observation) in self._observations

    def _unmark(self, uri: CraftUri, observation: str) -> None:
        self._observations.discard((uri, observation))

    def _version_token(self, uri: CraftUri) -> str | None:
        return self._version_tokens.get(uri)

    def _set_version_token(self, uri: CraftUri, token: str) -> None:
        self._version_tokens[uri] = token

    def _clear_incompatibility(self, uri: CraftUri, version_token: str | None) -> None:
        # A read already in flight cannot supersede a later incompatibility observation.
        if self.version_token(uri) == version_token:
            self._unmark(uri, "incompatible")
            self._unmark(replace(uri, digest=None), "incompatible")


def _reject_deleted(state: IndexState, store: StoreUri, identity: str) -> None:
    if state.is_deleted(store, identity):
        raise InvalidDataError("craft_index", "store served an index after deleting the Craft")


class MemoryIndexState(IndexState):
    """Thread-safe session memory. Applications must persist state for offline/restart use."""

    def __init__(self) -> None:
        self._indices: dict[tuple[StoreUri, str], CraftIndex] = {}
        self._deleted: set[tuple[StoreUri, str]] = set()
        self._lock = RLock()

    def get(self, store: StoreUri, identity: str) -> CraftIndex | None:
        """Read the newest index observed during this session."""
        with self._lock:
            return self._indices.get((store, identity))

    @contextmanager
    def _updating(self, _uri: CraftUri, /) -> Iterator[None]:
        with self._lock:
            yield

    def accept(self, store: StoreUri, index: CraftIndex) -> None:
        """Reject stale or rewritten indices before changing session memory."""
        with self._lock:
            _reject_deleted(self, store, index.id)
            previous = self.get(store, index.id)
            if previous is not None:
                check_index_successor(previous, index)
            self._indices[(store, index.id)] = index

    def mark_deleted(self, store: StoreUri, identity: str) -> None:
        """Forget the accepted index and remember the deletion for this session."""
        with self._lock:
            self._indices.pop((store, identity), None)
            self._deleted.add((store, identity))

    def is_deleted(self, store: StoreUri, identity: str) -> bool:
        """Report a deletion observed during this session."""
        with self._lock:
            return (store, identity) in self._deleted


class FileIndexState(IndexState):
    """Persist accepted indices under *root* so freshness survives restarts."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = RLock()

    @staticmethod
    def _path(root: Path, store: StoreUri, identity: str) -> Path:
        key = sha256(str(store).encode("utf-8")).hexdigest()
        return root / key / f"{identity}.json"

    def _record_path(self, store: StoreUri, identity: str) -> Path:
        path = self._path(self._root, store, identity)
        if path.is_file() or path.with_suffix(".deleted").is_file():
            return path
        slug = re.sub(r"[^A-Za-z0-9_.-]", "_", str(store))
        previous = self._root / slug / path.name
        if previous.is_file() or previous.with_suffix(".deleted").is_file():
            raise InvalidDataError(
                str(previous.parent),
                f"Unsupported index state directory. Verify its store identity and transfer the saved "
                f"index or deletion marker for {store} to {path.parent} before continuing.",
            )
        return path

    def _marker(self, uri: CraftUri, state: str) -> Path:
        path = self._path(self._root, uri.store, uri.id)
        suffix = state if uri.digest is None else f"{uri.digest.removeprefix('sha256:')}.{state}"
        return path.with_suffix(f".{suffix}")

    def _mark(self, uri: CraftUri, observation: str) -> None:
        self._marker(uri, observation).touch()

    def _marked(self, uri: CraftUri, observation: str) -> bool:
        return self._marker(uri, observation).is_file()

    def _unmark(self, uri: CraftUri, observation: str) -> None:
        self._marker(uri, observation).unlink(missing_ok=True)

    def _version_token(self, uri: CraftUri) -> str | None:
        try:
            return self._marker(uri, "version-token").read_text(encoding="ascii")
        except FileNotFoundError:
            return None

    def _set_version_token(self, uri: CraftUri, token: str) -> None:
        marker = self._marker(uri, "version-token")
        tmp = marker.with_suffix(".version-token.tmp")
        tmp.write_text(token, encoding="ascii")
        tmp.replace(marker)

    @contextmanager
    def _updating(self, uri: CraftUri, /) -> Iterator[None]:
        """Serialize an index and its observations across processes."""
        lock = self._marker(replace(uri, digest=None), "lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, lock.open("a+b") as stream:
            if sys.platform == "win32":
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def get(self, store: StoreUri, identity: str) -> CraftIndex | None:
        """Read the persisted index for this store and Craft ID."""
        path = self._record_path(store, identity)
        if not path.is_file():
            return None
        return parse_stored_index(path.read_bytes(), store, identity)

    def mark_deleted(self, store: StoreUri, identity: str) -> None:
        """Persist the deletion marker before discarding the accepted index."""
        uri = CraftUri(store, identity)
        with self._updating(uri):
            self._mark(uri, "deleted")
            self._path(self._root, store, identity).unlink(missing_ok=True)

    def is_deleted(self, store: StoreUri, identity: str) -> bool:
        """Report a persisted deletion marker."""
        return self._record_path(store, identity).with_suffix(".deleted").is_file()

    def _accept(self, store: StoreUri, index: CraftIndex) -> None:
        """Validate the successor, then persist its raw bytes atomically."""
        _reject_deleted(self, store, index.id)
        previous = self.get(store, index.id)
        if previous is not None:
            check_index_successor(previous, index)
        path = self._path(self._root, store, index.id)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(index.raw)
        tmp.replace(path)

    def accept(self, store: StoreUri, index: CraftIndex) -> None:
        """Accept the index under the same lock as deletion and version observations."""
        with self._updating(CraftUri(store, index.id)):
            self._accept(store, index)

    def accept_fetched(self, uri: CraftUri, index: CraftIndex, version_token: str | None) -> None:
        """Accept a fetch and clear holds under one lock."""
        with self._updating(uri):
            self._accept(uri.store, index)
            self._clear_incompatibility(uri, version_token)


@dataclass(frozen=True)
class _ClientState:
    """Bind verified store identities to client-owned freshness records."""

    storage: IndexState
    addressing: BackendAddressing
    canonicalize: StoreIdentity = exact_store
    store_identity: StoreIdentity = exact_store

    def canonical_craft(self, uri: CraftUri) -> CraftUri:
        """Resolve a Craft's store without changing its ID or revision pin."""
        self.validate_store(uri.store)
        store = self.canonicalize(uri.store)
        return uri if store == uri.store else replace(uri, store=store)

    def validate_store(self, store: StoreUri) -> None:
        """Enforce configured address scope before accessing storage or operations."""
        self.addressing.validate_store(store)

    def get(self, store: StoreUri, identity: str) -> CraftIndex | None:
        """Read through the binding's comparison key."""
        self.validate_store(store)
        return self.storage.get(self.store_identity(store), identity)

    def accept(self, store: StoreUri, index: CraftIndex) -> None:
        """Accept a successor under the same key used for reads."""
        self.validate_store(store)
        self.storage.accept(self.store_identity(store), index)

    def accept_fetched(self, uri: CraftUri, index: CraftIndex, version_token: str | None) -> None:
        """Accept an index and clear holds for the verified read."""
        self.storage.accept_fetched(self._state_key(uri), index, version_token)

    def version_token(self, uri: CraftUri) -> str | None:
        """Capture the current observation under the store comparison key."""
        return self.storage.version_token(self._state_key(uri))

    def mark_deleted(self, store: StoreUri, identity: str) -> None:
        """Record a deletion under the same key used for reads."""
        self.validate_store(store)
        self.storage.mark_deleted(self.store_identity(store), identity)

    def mark_revision_deleted(self, uri: CraftUri) -> None:
        """Persist the pin deletion under the store comparison key."""
        self.storage.mark_revision_deleted(self._state_key(uri))

    def is_revision_deleted(self, uri: CraftUri) -> bool:
        """Check the pin under the store comparison key."""
        return self.storage.is_revision_deleted(self._state_key(uri))

    def mark_incompatible(self, uri: CraftUri) -> None:
        """Record a version hold only for an already verified Craft or revision."""
        self.storage.mark_incompatible(self._state_key(uri))

    def is_incompatible(self, uri: CraftUri) -> bool:
        return self.storage.is_incompatible(self._state_key(uri))

    def _state_key(self, uri: CraftUri) -> CraftUri:
        self.validate_store(uri.store)
        return replace(uri, store=self.store_identity(uri.store))
