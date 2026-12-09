"""Portable SDK contracts against isolated GitHub storage implementations."""

from dataclasses import dataclass, replace

import pytest
import yaml
from csp_sdk.backend import (
    Backend,
    BackendAddressing,
    BackendOperations,
    LifecycleChange,
    ResultLimit,
    SearchQuery,
    SearchRequest,
    StoreSearchRequest,
)
from csp_sdk.client import Client
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from csp_sdk.testing import (
    check_concurrent_writers,
    check_deprecate,
    check_mutation_rejections,
    check_publish,
    check_reads,
    check_revoke,
    check_rpc_reads,
    check_rpc_rejections,
    check_search,
    check_search_follows_changes,
    check_search_ordering,
    check_store_search,
    check_update,
)
from helpers import (
    ACTOR,
    OTHER_ID,
    STORE,
    URI,
    BackendSetup,
    ConsumerSetup,
    capability,
    revision_files,
    seed,
)


@dataclass(frozen=True)
class _VerifiedMutations:
    backend: Backend
    client: Client

    @property
    def operations(self) -> BackendOperations:
        return replace(
            self.backend.operations,
            publish=capability(self.client, "publish").publish,
            update=capability(self.client, "update").update,
            deprecate=capability(self.client, "deprecate").deprecate,
            revoke=capability(self.client, "revoke").revoke,
        )

    @property
    def addressing(self) -> BackendAddressing:
        return self.backend.addressing


@pytest.fixture
def mutation_backend(consumer: ConsumerSetup) -> tuple[Backend, Backend]:
    """Run mutation contracts through direct storage or the verified client."""
    _, backend, target = consumer
    writer = _VerifiedMutations(backend, target) if isinstance(target, Client) else backend
    return writer, backend


class TestReadContracts:
    """Current and pinned retrieval, resolution, and missing resources."""

    def test_direct_reads(self, setup_backend: BackendSetup) -> None:
        """Validate GitHub operations with the portable read checks."""
        _, backend = setup_backend
        backend.operations.publish(URI, revision_files())

        check_reads(backend, URI, CraftUri(STORE, OTHER_ID))

    def test_rpc_reads(self, setup_backend: BackendSetup) -> None:
        """Validate discovery and read parity through the shared RPC server."""
        _, backend = setup_backend
        backend.operations.publish(URI, revision_files())

        check_rpc_reads(backend, URI, CraftUri(STORE, OTHER_ID))


class TestPublicationContracts:
    """Direct and verified publishers preserve complete revisions and history."""

    def test_publish(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Preserve submitted bytes, executable modes, identity, and publication actor."""
        writer, backend = mutation_backend
        files = revision_files(extra=File("references/run.sh", b"exit 0\n", executable=True))

        check_publish(
            writer,
            backend,
            URI,
            files,
            ACTOR,
        )

    def test_publish_preserves_model_usage(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Preserve model identities, input totals, cache details, zeros, and omitted counts through publication."""
        writer, backend = mutation_backend
        original = revision_files().get("CRAFT.md")
        header, body, _ = split_craft_document(original.content)
        data = yaml.safe_load(header)
        data["effort"] = {
            "model": {"name": "primary-model"},
            "model_usage": [
                {
                    "model": {"name": "contributing-model"},
                    "input_tokens": 1000,
                    "cache_read_tokens": 900,
                    "cache_write_tokens": 0,
                },
                {"model": {"name": "partial-model"}, "cache_read_tokens": 900},
            ],
        }
        craft = File("CRAFT.md", encode_craft_document(data, body))
        revision = build_revision(RevisionFiles((craft,)), media_types={"CRAFT.md": "text/markdown"})

        check_publish(writer, backend, URI, revision.files, ACTOR)

        assert revision.metadata.document()["effort"] == data["effort"]

    def test_publish_sdk_authored_revision(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Publish SDK-authored bytes through direct and verified operations and read over RPC."""
        writer, backend = mutation_backend
        media_types = {
            "CRAFT.md": "text/markdown",
            "references/run.sh": "text/plain",
        }
        files = RevisionFiles(
            (
                revision_files().get("CRAFT.md"),
                File("references/run.sh", b"exit 0\n", executable=True),
            )
        )
        revision = build_revision(files, media_types=media_types)

        result = check_publish(
            writer,
            backend,
            URI,
            revision.files,
            ACTOR,
        )

        assert result.digest == revision.digest
        check_rpc_reads(backend, URI, CraftUri(STORE, OTHER_ID))

    def test_update(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Retain publication history, deprecation, and bytes across a rename."""
        writer, backend = mutation_backend
        original = revision_files(extra=File("references/run.sh", b"exit 0\n", executable=True))
        first = backend.operations.publish(URI, original)
        backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)

        check_update(
            writer,
            backend,
            URI,
            revision_files("renamed", prior=original),
            ACTOR,
        )


class TestSearchContracts:
    """Known fixture locations and metadata exercise optional portable checks."""

    def test_search_ordering(self, setup_backend: BackendSetup) -> None:
        """Portable relevance selection survives store and connection result limits."""
        _, backend = setup_backend
        check_search_ordering(backend, STORE, revision_files)

    def test_search(self, setup_backend: BackendSetup) -> None:
        """Browse and metadata evidence preserve identities, bounds, and lifecycle ordering."""
        _, backend = setup_backend
        first = backend.operations.publish(URI, revision_files())
        other = CraftUri(STORE, OTHER_ID)
        backend.operations.publish(other, revision_files("other", OTHER_ID))
        request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="metadata")

        result = check_search(backend, request, (other, URI))

        assert [(hit.craft.name, hit.craft.description) for hit in result.hits] == [
            ("other", "Bound retries"),
            ("retry-helper", "Bound retries"),
        ]
        assert result.skipped == ()
        assert result.errors == ()
        backend.operations.deprecate(other, LifecycleChange("Retired"), backend.operations.fetch(other).index.digest)
        bounded = check_search(backend, SearchRequest(stores=(STORE,), limit=1), (URI,))
        assert bounded.skipped == (ResultLimit(),)
        assert bounded.hits[0].craft.default_revision_digest == first.revision
        check_search(backend, SearchRequest(stores=(STORE,)), (URI, other))

    def test_search_follows_changes(self, setup_backend: BackendSetup) -> None:
        """Committed publication, rename, deprecation, and revocation reach search."""
        _, backend = setup_backend

        check_search_follows_changes(backend, backend, STORE, revision_files)

    def test_store_search(self, setup_backend: BackendSetup) -> None:
        """Explicit prefixes and limits select exact known candidates through the production factory."""
        api, backend = setup_backend
        seed(api, "alice/other")
        api.search_stores = ["alice/store", "alice/other"]
        other = StoreUri("csp+https://github.com/alice/other")

        check_store_search(
            backend, StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/"), (other, STORE)
        )
        check_store_search(
            backend, StoreSearchRequest(limit=1, store_uri_prefix="csp+https://github.com/alice/"), (other,)
        )
        check_store_search(backend, StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/store"), (STORE,))


class TestLifecycleContracts:
    """Lifecycle writes preserve retained bytes and reject stale preconditions."""

    def test_deprecate(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Set and clear Craft deprecation without altering its revisions."""
        writer, backend = mutation_backend
        files = revision_files(extra=File("references/run.sh", b"exit 0\n", executable=True))
        backend.operations.publish(URI, files)

        check_deprecate(
            writer,
            backend,
            URI,
            LifecycleChange("Retired"),
        )

    def test_revoke(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Set and clear pinned revocation while retaining archival access."""
        writer, backend = mutation_backend
        files = revision_files(extra=File("references/run.sh", b"exit 0\n", executable=True))
        first = backend.operations.publish(URI, files)
        pinned = CraftUri(STORE, URI.id, first.revision)

        check_revoke(
            writer,
            backend,
            pinned,
            LifecycleChange("Unsafe"),
        )


class TestRejectionContracts:
    """Invalid requests fail with canonical errors and leave the store unchanged."""

    def test_mutation_rejections(self, mutation_backend: tuple[Backend, Backend]) -> None:
        """Reject stale digests, duplicate or unknown identities, and misplaced revision pins."""
        writer, backend = mutation_backend
        files = revision_files()
        backend.operations.publish(URI, files)

        check_mutation_rejections(
            writer,
            backend,
            URI,
            files,
            ACTOR,
            absent=(CraftUri(STORE, OTHER_ID), revision_files("other-craft", identity=OTHER_ID)),
        )

    def test_rpc_rejections(self, setup_backend: BackendSetup) -> None:
        """Keep canonical codes and failed-lookup details on the wire for invalid requests."""
        _, backend = setup_backend
        files = revision_files()
        backend.operations.publish(URI, files)

        check_rpc_rejections(
            backend, URI, files, ACTOR, (CraftUri(STORE, OTHER_ID), revision_files("other-craft", identity=OTHER_ID))
        )


class TestConcurrentWriters:
    """Racing writers lose no change and merge no conflicting one."""

    def test_concurrent_writers(self, setup_backend: BackendSetup) -> None:
        """Commit unrelated publications together and let one conflicting write win."""
        _, backend = setup_backend

        check_concurrent_writers(backend, backend, STORE, revision_files)


def test_funding_survives_publication_and_verified_rpc(mutation_backend: tuple[Backend, Backend]) -> None:
    """Preserve every support destination and native document byte through storage and RPC."""
    writer, backend = mutation_backend
    original = revision_files().get("CRAFT.md")
    header, body, _ = split_craft_document(original.content)
    data = yaml.safe_load(header)
    data["funding"] = [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}]
    raw = encode_craft_document(data, body)
    revision = build_revision(RevisionFiles((File("CRAFT.md", raw),)), media_types={"CRAFT.md": "text/markdown"})
    fetched = check_publish(writer, backend, URI, revision.files, ACTOR)
    assert fetched.metadata.document()["funding"] == data["funding"]
    assert fetched.files.get("CRAFT.md").content == raw
    check_rpc_reads(backend, URI, CraftUri(STORE, OTHER_ID))
