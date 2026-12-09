"""Verified content is reused only for identical sources and current publication state."""

import json
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, create_autospec

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from csp_sdk.server import serve_streams
from csp_sdk.toolbox import file_store
from csp_sdk.toolbox.cache import ProjectionCache
from helpers import ID, OTHER_ID, STORE, URI, make_backend, revision_files, store_tree

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository
from csp_backend_github.store_reader import MaterializationCaches, StoreReader

PREPARATIONS_AFTER_RESTART = 2


def test_entrypoint_cache_defers_supporting_files(tmp_path: Path) -> None:
    """Control files support cold and restarted use without a README or attachment reads."""
    api, publisher = make_backend()
    attachment = File("references/large.bin", b"\x00\xff" * 100_000)
    files = revision_files(extra=attachment)
    published = publisher.operations.publish(URI, files)
    del store_tree(api)[".csp_store/README.md"]
    first = BackendFactory().github(apis={"github.com": api}, cache_dir=tmp_path)
    expected = {file.path: file for file in files.files if file.path != attachment.path}
    assert {file.path: file for file in first.operations.fetch(URI).files.files} == expected
    restarted = BackendFactory().github(apis={"github.com": api}, cache_dir=tmp_path)
    for backend in (first, restarted):
        api.calls.clear()
        assert {file.path: file for file in backend.operations.fetch(URI).files.files} == expected
        assert len(api.calls) == 1
    assert not list(tmp_path.rglob("large.bin"))
    pinned = CraftUri(STORE, ID, published.revision)
    assert first.operations.fetch_file(pinned, attachment.path) == attachment
    assert list(tmp_path.rglob("large.bin"))
    api.repos["alice/store"]["read"] = False
    with pytest.raises(OperationError):
        first.operations.fetch(URI)


def test_metadata_cache_retains_frontmatter_for_large_documents() -> None:
    """Bodies larger than the metadata budget do not evict either verified projection."""
    api, backend = make_backend()
    for identity, name in ((ID, "first"), (OTHER_ID, "second")):
        header, _, _ = split_craft_document(revision_files(name, identity).get(CRAFT_DOCUMENT_FILENAME).content)
        raw = b"---\n" + header + b"---\n" + b"x" * 4096
        revision = build_revision(
            RevisionFiles((File(CRAFT_DOCUMENT_FILENAME, raw),)), media_types={CRAFT_DOCUMENT_FILENAME: "text/markdown"}
        )
        backend.operations.publish(CraftUri(STORE, identity), revision.files)
    caches = MaterializationCaches(
        ProjectionCache(), ProjectionCache(max_bytes=1024), ProjectionCache(), ProjectionCache()
    )
    reader = StoreReader(Repository(api, GitHubAddressing("github.com")), materials=caches)
    snapshot = reader.snapshot(STORE)
    indices = reader.indices(snapshot)
    first = reader.metadata(snapshot, indices[ID])
    second = reader.metadata(snapshot, indices[OTHER_ID])
    assert len(first.metadata.raw) + len(second.metadata.raw) <= caches.metadata.max_bytes
    api.calls.clear()
    assert reader.metadata(snapshot, indices[ID]) is first
    assert reader.metadata(snapshot, indices[OTHER_ID]) is second
    assert api.calls == []


def test_search_cache_survives_separate_stdio_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One connection retains prepared content across independently dispatched calls."""
    _, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    prepared = create_autospec(
        file_store.FileStoreReader.search_content, side_effect=file_store.FileStoreReader.search_content
    )
    monkeypatch.setattr(file_store.FileStoreReader, "search_content", prepared)
    request = {
        "jsonrpc": "2.0",
        "method": "crafts/search",
        "params": {"store_uris": [str(STORE)], "query": {"text": "bound"}, "target": "content"},
    }
    source = BytesIO(b"\n".join(dump({**request, "id": identity}) for identity in (1, 2)) + b"\n")
    destination = BytesIO()
    serve_streams(backend, source, destination)
    responses = [json.loads(line) for line in destination.getvalue().splitlines()]
    assert all(reply["result"]["hits"] for reply in responses)
    assert [reply["id"] for reply in responses] == [1, 2]
    prepared.assert_called_once()


def test_prepared_search_survives_calls_and_restarts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A restart rebuilds prepared text from native files without downloading payloads."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(
        URI, revision_files(extra=File("references/example.txt", "Straße needle\nneedle".encode()))
    )
    prepared = create_autospec(
        file_store.FileStoreReader.search_content, side_effect=file_store.FileStoreReader.search_content
    )
    monkeypatch.setattr(file_store.FileStoreReader, "search_content", prepared)
    query = SearchRequest(stores=(STORE,), query=SearchQuery("STRASSE"), target="content")
    expected = backend.operations.search(query)
    assert expected.hits
    assert backend.operations.search(query) == expected
    assert prepared.call_count == 1
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()
    assert restarted.operations.search(query) == expected
    assert restarted.operations.search(
        SearchRequest(stores=(STORE,), query=SearchQuery("needle"), target="content")
    ).hits
    assert prepared.call_count == PREPARATIONS_AFTER_RESTART
    assert not any("/git/blobs/" in path for path, _, _ in api.calls)


def test_hot_fetch_reuses_verified_objects_and_cold_fetch_reverifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restarted bundles pass the SDK verifier; subsequent calls reuse immutable objects."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files(extra=File("references/example.bin", b"\x00\xff", executable=True)))
    verified = Mock(wraps=file_store.verify_content)
    monkeypatch.setattr("csp_backend_github.store_reader.verify_content", verified)
    monkeypatch.setattr("csp_backend_github.filesystem_snapshots.verify_content", verified)
    first = backend.operations.fetch(URI)
    assert backend.operations.fetch(URI) == first
    assert verified.call_count == 1
    verified.reset_mock()
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()
    assert restarted.operations.fetch(URI) == first
    verified.assert_called_once()
    assert not any("/git/blobs/" in path for path, _, _ in api.calls)


def test_unchanged_revision_survives_other_publications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unrelated new head does not reverify unchanged Craft metadata or content."""
    _, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    assert backend.operations.search(query).hits
    verified = Mock(wraps=file_store.verify_metadata)
    monkeypatch.setattr(file_store, "verify_metadata", verified)
    other = CraftUri(STORE, OTHER_ID)
    backend.operations.publish(other, revision_files("other", OTHER_ID))
    assert {hit.craft.uri for hit in backend.operations.search(query).hits} == {URI, other}
    verified.assert_not_called()


@pytest.mark.parametrize("fault", ["bytes", "mode"])
def test_changed_revision_objects_do_not_reuse_verification(tmp_path: Path, fault: str) -> None:
    """Tampering under a published digest forces verification and fails search."""
    api, backend = make_backend(tmp_path)
    first = backend.operations.publish(URI, revision_files())
    query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    assert backend.operations.search(query).hits
    files = api.files("alice/store")
    path = f".csp_store/crafts/{ID}/revisions/{first.revision[7:]}/CRAFT.md"
    if fault == "bytes":
        files[path] = files[path].replace(b"bound", b"fault")
    api.seed("alice/store", files)
    if fault == "mode":
        store_tree(api)[path]["mode"] = "100755"
    result = backend.operations.search(query)
    assert result.hits == ()
    assert result.errors[0].code == "InvalidStoredData"


@pytest.mark.parametrize("reader", ["direct", "snapshot"])
def test_warm_content_obeys_revocation_access_and_revision_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """Derived content cannot override current authoritative lifecycle or access."""
    api, backend = make_backend(tmp_path)
    first = backend.operations.publish(URI, revision_files())
    query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    assert backend.operations.search(query).hits
    backend.operations.revoke(CraftUri(STORE, ID, first.revision), LifecycleChange("Unsafe"), first.index.digest)
    assert backend.operations.search(query).hits == ()
    if reader == "snapshot":
        monkeypatch.setattr(StoreReader, "fetch", Mock(return_value=None))
    pinned = CraftUri(STORE, ID, first.revision)
    request = {"jsonrpc": "2.0", "method": "crafts/fetch"}
    source = BytesIO(
        b"".join(
            dump({**request, "id": number, "params": {"craft_uri": str(uri)}}) + b"\n"
            for number, uri in enumerate((URI, pinned), start=1)
        )
    )
    destination = BytesIO()
    serve_streams(backend, source, destination)
    refusal, inspection = (json.loads(line) for line in destination.getvalue().splitlines())
    assert refusal == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {
            "code": 1012,
            "message": "revoked",
            "data": {"resource": {"kind": "revision"}, "default_revision_digest": first.revision},
        },
    }
    inspected = inspection["result"]
    assert inspected["craft"]["revision"]["digest"] == first.revision
    assert inspected["craft"]["index"]["revisions"][first.revision]["revoked"] is not None
    with pytest.raises(OperationError) as failure:
        backend.operations.fetch(CraftUri(STORE, ID, "sha256:" + "0" * 64))
    assert failure.value.code == "NotFound"
    assert failure.value.details.resource.kind == "revision"
    api.repos["alice/store"]["read"] = False
    assert backend.operations.search(query).errors


@pytest.mark.parametrize("filename", ["CRAFT.md", "craft_manifest.json"])
def test_corrupt_native_inputs_rebuild_from_authoritative_sources(tmp_path: Path, filename: str) -> None:
    """Native file corruption cannot become metadata or content search evidence."""
    api, backend = make_backend(tmp_path)
    backend.operations.publish(URI, revision_files())
    query = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content")
    expected = backend.operations.search(query)
    assert expected.hits
    path = next(tmp_path.rglob(filename))
    original = path.read_bytes()
    path.write_bytes(b"corrupted native bytes")
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    assert restarted.operations.search(query) == expected
    assert path.read_bytes() == original


def test_snapshot_listing_is_indexed_once_for_multiple_crafts() -> None:
    """Revision cache keys and manifest checks share the same immutable prefix index."""
    api, backend = make_backend()
    for identity, name in ((ID, "first"), (OTHER_ID, "second")):
        backend.operations.publish(CraftUri(STORE, identity), revision_files(name, identity))

    class CountedEntries(dict):
        traversals = 0

        def items(self) -> object:
            self.traversals += 1
            return super().items()

    caches = MaterializationCaches(ProjectionCache(), ProjectionCache(), ProjectionCache(), ProjectionCache())
    reader = StoreReader(Repository(api, GitHubAddressing("github.com")), materials=caches)
    snapshot = reader.snapshot(STORE)
    entries = CountedEntries(snapshot.entries)
    snapshot = replace(snapshot, entries=entries)
    assert len(reader.catalog(snapshot)) == PREPARATIONS_AFTER_RESTART
    for index in reader.indices(snapshot).values():
        reader.content(snapshot, index, index.default_revision_digest)
    assert entries.traversals == 1
