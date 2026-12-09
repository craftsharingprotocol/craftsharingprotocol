"""Immutable, typed business operations supplied by functions or bound methods."""

from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from csp_sdk.backend.addressing import BackendAddressing
from csp_sdk.backend.audience import StoreAudience
from csp_sdk.backend.contracts import (
    DeleteResult,
    DeletionChange,
    FetchContentResult,
    FetchResult,
    FileLink,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    StoreCreateResult,
    StoreSearchRequest,
)
from csp_sdk.backend.listing import CraftListPage, CraftListRequest
from csp_sdk.backend.search import SearchRequest, SearchResult, StoreSearchHit
from csp_sdk.model import CraftUri, RevisionFiles, StoreUri
from csp_sdk.model.revision import File, Manifest


class Fetch(Protocol):
    """Retrieve one published Craft revision and its current publication state.

    Behavior: [Fetch](../../../../specification/spec/protocol.md#crafts-fetch).
    Contract check: [check_retrieval](../testing/checks.py).
    """

    def __call__(self, uri: CraftUri, /) -> FetchResult:
        """Return identity, index, manifest and verified CRAFT.md bytes."""
        ...


class FetchContent(Protocol):
    """Consume a trusted backend's projections without retrieving original control files."""

    def __call__(self, uri: CraftUri, /) -> FetchContentResult:
        """Return content and current publication state for the requested identity."""
        ...


class FetchFile(Protocol):
    """Retrieve one exact file from a pinned, published revision.

    Behavior: [Fetch a revision file](../../../../specification/spec/protocol.md#crafts-assets-fetch).
    Contract check: [check_rpc_reads](../testing/rpc.py), [check_rpc_rejections](../testing/rpc.py).
    """

    def __call__(self, uri: CraftUri, path: str, /) -> File:
        """Verify publication and the requested manifest or manifest-listed file."""
        ...


class FetchFiles(Protocol):
    """Retrieve several exact files from a pinned, published revision in request order.

    Behavior: [Fetch a revision file](../../../../specification/spec/protocol.md#crafts-assets-fetch).
    Integration checks: [file batch tests](../../../tests/unit/test_file_batches.py).
    """

    def __call__(self, uri: CraftUri, manifest: Manifest, paths: Sequence[str], /) -> Iterable[File]:
        """Yield each requested manifest-listed file in order; the caller verifies its bytes."""
        ...


class FetchScope(Protocol):
    """Share reads within one operation or fetch-only RPC frame.

    Scopes must be reentrant, isolate callers, and discard their state on exit.
    Behavior: [RPC binding](../../../../specification/spec/protocol.md#base-protocol).
    Integration checks: [fetch scope tests](../../../../implementations/backends/github/tests/test_fetch_scope.py).
    """

    def __call__(self) -> AbstractContextManager[None]:
        """Return a scope that preserves per-file verification and current access checks."""
        ...


class FetchFileLink(Protocol):
    """Locate a published file through a verified immutable storage binding."""

    def __call__(self, uri: CraftUri, path: str, /, *, allow_small: bool = False) -> FileLink | None:
        """Verify the pinned asset and bypass the size preference when allow_small is true."""
        ...


class FileLinkProvider(Protocol):
    """Locate verified file bytes at an immutable storage object."""

    def __call__(self, uri: CraftUri, file: File, /, *, allow_small: bool = False) -> FileLink | None:
        """Locate verified bytes and bypass the size preference when allow_small is true."""
        ...


class Resolve(Protocol):
    """Resolve the complete current store summary.

    Behavior: [Resolve](../../../../specification/spec/protocol.md#stores-resolve).
    Contract check: [check_reads](../testing/reads.py).
    """

    def __call__(self, store: StoreUri) -> ResolveResult:
        """Return canonical store metadata and audience scope."""
        ...


class CreateStore(Protocol):
    """Create an absent store with exact metadata and audience scope."""

    def __call__(self, store: StoreUri, metadata: bytes, store_audience: StoreAudience) -> StoreCreateResult:
        """Return the committed metadata digest and actual store audience scope."""
        ...


class UpdateStore(Protocol):
    """Replace metadata under the caller's reviewed metadata digest."""

    def __call__(self, store: StoreUri, metadata: bytes, expected: str) -> str:
        """Commit the replacement at the canonical store URI and return its metadata digest."""
        ...


class Publish(Protocol):
    """Publish a revision with an optional source address.

    Behavior: [Publish](../../../../specification/spec/protocol.md#crafts-publish).
    Contract check: [check_publish](../testing/checks.py), [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(self, uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> MutationResult:
        """Return the committed publication acknowledgement."""
        ...


class Update(Protocol):
    """Replace a revision under the caller's index precondition.

    Behavior: [Update](../../../../specification/spec/protocol.md#crafts-update).
    Contract check: [check_update](../testing/mutations.py), [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(
        self,
        uri: CraftUri,
        files: RevisionFiles,
        expected_index_digest: str,
        source: CraftUri | None = None,
    ) -> MutationResult:
        """Return the committed publication acknowledgement."""
        ...


class Deprecate(Protocol):
    """Set or clear a Craft's advisory deprecation under an index precondition.

    Behavior: [Deprecate](../../../../specification/spec/protocol.md#crafts-deprecate).
    Contract check: [check_deprecate](../testing/mutations.py), [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str, /
    ) -> MutationResult:
        """Return the committed index with the requested deprecation state."""
        ...


class Revoke(Protocol):
    """Set or clear one revision's revocation under an index precondition.

    Behavior: [Revoke a revision](../../../../specification/spec/protocol.md#crafts-revisions-revoke).
    Contract check: [check_revoke](../testing/mutations.py), [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str, /
    ) -> MutationResult:
        """Return the committed index for the pinned revision's revocation state."""
        ...


class DeleteCraft(Protocol):
    """Delete a Craft and every revision file under an index precondition, leaving a tombstone.

    Behavior: [Delete a Craft](../../../../specification/spec/protocol.md#crafts-delete).
    Contract check: [check_delete](../testing/mutations.py), [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str, /) -> DeleteResult:
        """Return the committed index of the deleted Craft."""
        ...


class DeleteRevision(Protocol):
    """Delete one non-default revision's files under an index precondition, keeping its record.

    Behavior: [Delete a revision](../../../../specification/spec/protocol.md#crafts-revisions-delete).
    Contract check: [check_delete_revision](../testing/mutations.py),
    [check_mutation_rejections](../testing/mutations.py).
    """

    def __call__(self, uri: CraftUri, deletion: DeletionChange, expected_index_digest: str, /) -> RevisionDeleteResult:
        """Return the committed index."""
        ...


class Search(Protocol):
    """Search published Crafts with bounded evidence and explicit omissions.

    Behavior: [Search and browse](../../../../specification/spec/protocol.md#crafts-search).
    Contract check: [check_search](../testing/search.py).
    """

    def __call__(self, request: SearchRequest, /) -> SearchResult:
        """Return matching summaries, skipped details, and per-store failures."""
        ...


class ListCrafts(Protocol):
    """List one store's Craft catalog summaries.

    Behavior: [List](../../../../specification/spec/protocol.md#crafts-list).
    Contract check: [check_rpc_reads](../testing/rpc.py).
    """

    def __call__(self, request: CraftListRequest, /) -> CraftListPage:
        """Return summaries in ascending name order and a cursor when more may follow."""
        ...


class SearchStores(Protocol):
    """Search store metadata or browse candidates within the requested prefix and limit.

    Behavior: [Store search](../../../../specification/spec/protocol.md#stores-search).
    Contract check: [check_store_search](../testing/search.py).
    """

    def __call__(self, request: StoreSearchRequest, /) -> tuple[StoreSearchHit, ...]:
        """Return unique candidate addresses that still require canonical resolution."""
        ...


@dataclass(frozen=True, kw_only=True)
class BackendOperations:
    """Supply synchronous callables for supported operations; omit others with None.

    Fetch is required. Serving RPC also requires resolve. Set content_search to False when
    search covers metadata only; the RPC binding then advertises and accepts only that target. Type checkers validate
    callable signatures and results; Python does not enforce annotations at runtime.
    FetchScope defines optional read sharing. Frames containing other methods
    do not share a scope across calls.
    """

    fetch: Fetch
    fetch_content: FetchContent | None = None
    fetch_file: FetchFile | None = None
    fetch_files: FetchFiles | None = None
    fetch_file_link: FetchFileLink | None = None
    file_link: FileLinkProvider | None = None
    fetch_scope: FetchScope | None = None
    resolve: Resolve | None = None
    whoami: Callable[[str], str | None] | None = None
    list_crafts: ListCrafts | None = None
    publish: Publish | None = None
    update: Update | None = None
    deprecate: Deprecate | None = None
    revoke: Revoke | None = None
    delete: DeleteCraft | None = None
    delete_revision: DeleteRevision | None = None
    search: Search | None = None
    content_search: bool = True
    search_stores: SearchStores | None = None
    create_store: CreateStore | None = None
    update_store: UpdateStore | None = None


class Backend(Protocol):
    """Expose fixed operations and trusted local addressing for a configured backend."""

    @property
    def operations(self) -> BackendOperations:
        """Return the operations supplied by the backend's composition root."""
        ...

    @property
    def addressing(self) -> BackendAddressing:
        """Return the backend's immutable address and identity policy."""
        ...


@dataclass(frozen=True)
class StaticBackend:
    """Pair fixed operations with addressing for a backend that needs no other state."""

    operations: BackendOperations
    addressing: BackendAddressing


@dataclass(frozen=True, kw_only=True)
class StdioRegistration:
    """Trusted local command and address semantics, never supplied by a remote peer."""

    addressing: BackendAddressing
    command: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.command, tuple)
            or not self.command
            or any(not isinstance(argument, str) or not argument or "\0" in argument for argument in self.command)
        ):
            raise ValueError("registration command must be a nonempty tuple of nonempty argv strings")
