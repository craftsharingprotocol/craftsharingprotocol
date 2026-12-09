"""Backend content retrieval across independent stores, snapshots and access failures."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange
from csp_sdk.backend.search import ContentMatch, ResultLimit, SearchFailure, SearchQuery, SearchRequest
from csp_sdk.errors import CspErrorCode, ErrorDetails, OperationError, UnauthenticatedError, UnavailableError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, make_backend, revision_files, seed, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.content_search import GitHubContentSearch
from csp_backend_github.errors import GitHubReason, detail
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import StoreReader


def searcher(setup: BackendSetup, store_uris: Callable[[], tuple[StoreUri, ...]] | None = None) -> GitHubContentSearch:
    """Compose the search operation with controlled store search."""
    repository = Repository(setup[0], GitHubAddressing("github.com"))
    return GitHubContentSearch(StoreReader(repository), store_uris or (lambda: (STORE,)))


def test_payload_only_match(setup_backend: BackendSetup) -> None:
    """Search verified payloads even when catalog text does not match."""
    api, backend = setup_backend
    published = backend.operations.publish(
        URI, revision_files(extra=File("references/reference.md", b"Read Retry-After."))
    )
    api.calls.clear()
    result = searcher(setup_backend).search(SearchRequest(query=SearchQuery("retry-after"), target="all"))
    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert result.hits[0].craft.default_revision_digest == published.revision
    assert isinstance(result.hits[0].matches[0], ContentMatch)
    assert not result.skipped
    assert not result.errors
    assert all(method == "GET" or (path, method) == ("graphql", "POST") for path, method, _ in api.calls)


def test_browse_and_metadata_avoid_payload_reads(setup_backend: BackendSetup) -> None:
    """An absent query and metadata-only scope never read payload blobs."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files(extra=File("references/support.md", b"Support")))
    payload = store_tree(api)[f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/references/support.md"]["sha"]
    for request in (SearchRequest(), SearchRequest(query=SearchQuery("Bound"), target="metadata")):
        api.calls.clear()
        result = searcher(setup_backend).search(request)
        assert result.hits
        assert not any(endpoint.endswith("/git/blobs/" + payload) for endpoint, _, _ in api.calls)


def test_limit_keeps_scanning_and_reports_skips(setup_backend: BackendSetup) -> None:
    """Output bounds do not suppress coverage information from later crafts."""
    _, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    backend.operations.publish(
        CraftUri(STORE, OTHER_ID),
        revision_files("other", OTHER_ID, extra=File("references/invalid.txt", b"\xff")),
    )
    result = searcher(setup_backend).search(SearchRequest(query=SearchQuery("Bound"), limit=1, target="all"))
    assert len(result.hits) == 1
    assert ResultLimit() in result.skipped
    assert any(item.reason == "invalid_utf8" for item in result.skipped)


def test_inaccessible_store_keeps_other_results(setup_backend: BackendSetup) -> None:
    """Keep valid results and explicitly identify caller-supplied inaccessible scope."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    seed(api, "bob/store")
    api.repos["bob/store"]["read"] = False
    result = searcher(setup_backend).search(SearchRequest(stores=(STORE, StoreUri("csp+https://github.com/bob/store"))))
    assert [hit.craft.uri for hit in result.hits] == [URI]
    assert result.skipped or result.errors
    assert result.errors[0].store == StoreUri("csp+https://github.com/bob/store")


def test_corrupt_payload_is_a_store_failure(setup_backend: BackendSetup) -> None:
    """Never surface snippets from content that fails manifest verification."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, revision_files())
    path = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/CRAFT.md"
    original = store_tree(api)[path]
    damaged = b"x" * original["size"]
    original["sha"] = api.blob(damaged)
    result = searcher(setup_backend).search(SearchRequest(query=SearchQuery("x"), target="all"))
    assert not result.hits
    assert result.errors[0].code == "InvalidStoredData"


def test_default_revision_and_revocation(setup_backend: BackendSetup) -> None:
    """Search the default revision and hide it when revoked."""
    _, backend = setup_backend
    original = revision_files(extra=File("references/details.md", b"obsolete marker"))
    first = backend.operations.publish(URI, original)
    second = backend.operations.update(
        URI,
        revision_files(prior=original, extra=File("references/details.md", b"current marker")),
        first.index.digest,
    )
    operation = searcher(setup_backend)
    assert not operation.search(SearchRequest(query=SearchQuery("obsolete"), target="all")).hits
    assert (
        operation.search(SearchRequest(query=SearchQuery("current"), target="all"))
        .hits[0]
        .craft.default_revision_digest
        == second.revision
    )
    backend.operations.revoke(CraftUri(STORE, ID, second.revision), LifecycleChange("Unsafe"), second.index.digest)
    assert not operation.search(SearchRequest()).hits


def test_store_search_failure_is_explicit(setup_backend: BackendSetup) -> None:
    """A failed store search cannot look like an empty successful search."""

    def unavailable() -> tuple[StoreUri, ...]:
        raise UnavailableError("internal dependency diagnostics")

    result = searcher(setup_backend, unavailable).search(SearchRequest())
    assert result.skipped or result.errors
    assert result.errors[0].store is None


def test_unauthenticated_store_search_fails_the_search(setup_backend: BackendSetup) -> None:
    """A signed-out caller is told to sign in, not shown an incomplete search."""

    def signed_out() -> tuple[StoreUri, ...]:
        raise UnauthenticatedError("internal dependency diagnostics")

    with pytest.raises(OperationError) as error:
        searcher(setup_backend, signed_out).search(SearchRequest())
    assert error.value.code == "Unauthenticated"


def test_rate_limited_store_search_keeps_github_detail(setup_backend: BackendSetup) -> None:
    """A backend-wide store search failure keeps its wait and GitHub reason."""
    facts = detail(GitHubReason.RATE_LIMITED, httpStatus=429)

    def limited() -> tuple[StoreUri, ...]:
        raise UnavailableError("internal dependency diagnostics", retry_after=30, backend=facts)

    result = searcher(setup_backend, limited).search(SearchRequest())
    assert result.errors == (
        SearchFailure(CspErrorCode.UNAVAILABLE, None, ErrorDetails(retry_after=30, backend=facts)),
    )


def test_scope_is_checked_before_reading(setup_backend: BackendSetup) -> None:
    """Reject another registration's stores before reading them."""
    with pytest.raises(OperationError, match="registered backend"):
        searcher(setup_backend).search(SearchRequest(stores=(StoreUri("csp+other://bob/store"),)))


def test_visibility_change_keeps_authorized_snapshot(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local matching uses the state authorized at snapshot acquisition."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    operation = searcher(setup_backend)
    read = operation.reader.content

    def change(*args: object, **kwargs: object) -> object:
        revision = read(*args, **kwargs)
        api.repos["alice/store"]["visibility"] = "public"
        return revision

    monkeypatch.setattr(operation.reader, "content", change)
    result = operation.search(SearchRequest(query=SearchQuery("Bound"), target="all"))
    assert result.hits
    assert not result.errors


def test_no_partial_catalog_from_invalid_index(setup_backend: BackendSetup) -> None:
    """An invalid authoritative index invalidates that store's contribution."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    tree = store_tree(api)
    path = f".csp_store/crafts/{ID}/craft_index.json"
    entry = tree[path]
    raw = json.dumps({}).encode()
    tree[path] = {**entry, "sha": api.blob(raw), "size": len(raw)}
    result = searcher(setup_backend).search(SearchRequest())
    assert not result.hits
    assert result.errors[0].code == "InvalidStoredData"


def test_actor_change_rejects_complete_response(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Evidence cannot cross an authenticated caller change during the request."""
    api, backend = setup_backend
    backend.operations.publish(URI, revision_files())
    operation = searcher(setup_backend)
    read = operation.reader.content

    def change(*args: object, **kwargs: object) -> object:
        revision = read(*args, **kwargs)
        api.actor = "bob"
        return revision

    monkeypatch.setattr(operation.reader, "content", change)
    with pytest.raises(OperationError, match="caller changed") as error:
        operation.search(SearchRequest(query=SearchQuery("Bound"), target="all"))
    assert error.value.reason == "authentication_changed"


def test_head_change_preserves_searched_revision(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """A concurrent publication cannot mix a new revision into old match evidence."""
    _, backend = setup_backend
    files = revision_files(extra=File("references/details.md", b"original marker"))
    first = backend.operations.publish(URI, files)
    operation = searcher(setup_backend)
    read = operation.reader.content

    def publish(*args: object, **kwargs: object) -> object:
        revision = read(*args, **kwargs)
        backend.operations.update(
            URI,
            revision_files(prior=files, extra=File("references/details.md", b"replacement")),
            first.index.digest,
        )
        return revision

    monkeypatch.setattr(operation.reader, "content", publish)
    result = operation.search(SearchRequest(query=SearchQuery("original marker"), target="all"))
    assert result.hits[0].craft.default_revision_digest == first.revision
    assert backend.operations.fetch(URI).index.default_revision_digest != first.revision


def test_deferred_cache_failure_preserves_other_store_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed store flush remains a scoped failure while healthy results survive."""
    api, publisher = make_backend()
    other = StoreUri("csp+https://github.com/bob/store")
    seed(api, "bob/store")
    publisher.operations.publish(URI, revision_files())
    publisher.operations.publish(CraftUri(other, OTHER_ID), revision_files("other", OTHER_ID))
    backend = BackendFactory().github(apis={"github.com": api}, cache_dir=tmp_path)
    original = FilesystemSnapshots._write  # noqa: SLF001  Inject a native disk failure at the persistence boundary.

    def write(self: FilesystemSnapshots, path: Path, content: bytes, *, executable: bool = False) -> None:
        if path.parts[:3] == ("github.com", "alice", "store") and path.name == "CRAFT.md":
            raise OSError("cache disk failure")
        original(self, path, content, executable=executable)

    monkeypatch.setattr(FilesystemSnapshots, "_write", write)
    result = backend.operations.search(
        SearchRequest(stores=(STORE, other), query=SearchQuery("bound"), target="content")
    )
    assert [hit.craft.uri for hit in result.hits] == [CraftUri(other, OTHER_ID)]
    assert len(result.errors) == 1
    assert result.errors[0].store == STORE
    assert result.errors[0].code == "Unavailable"
