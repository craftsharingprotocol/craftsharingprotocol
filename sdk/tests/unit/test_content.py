"""Partial retrieval verifies requested bytes and keeps complete retrieval explicit."""

from dataclasses import replace

import pytest
from helpers import STORE, URI, build_revision, fetch_projection, file_store_snapshot, response

from csp_sdk.backend import BackendOperations, FetchResult, StaticBackend, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import InvalidStoredDataError, OperationError, Resource, ResourceKind
from csp_sdk.model import encode_index
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.metadata import parse_metadata
from csp_sdk.model.revision import (
    CraftContent,
    File,
    RevisionFiles,
    VerifiedContent,
    VerifiedRevision,
    verify_content,
    verify_revision,
)
from csp_sdk.model.revision import (
    build_revision as build_canonical_revision,
)
from csp_sdk.rpc.wire import decode_fetch_content
from csp_sdk.toolbox.file_store import FileStoreReader, revision_root

SUPPORT = "references/example.txt"


def content_response(*, support: bytes = b"Support") -> FetchResult:
    """Bind independently hashed attachments to a current publication record."""
    original = response()
    files, digest = build_revision(extra=(File(SUPPORT, support),))
    index = original.index.document()
    index["revisions"] = {digest: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = digest
    return replace(original, index=encode_index(index, STORE), files=files)


def test_partial_content_does_not_claim_complete_revision() -> None:
    """The same partial input is usable content and an invalid complete bundle."""
    result = content_response()
    partial = RevisionFiles(tuple(file for file in result.files.files if file.path != SUPPORT))
    content = verify_content(partial, result.index.default_revision_digest)
    assert isinstance(content, VerifiedContent)
    assert not isinstance(content, VerifiedRevision)
    with pytest.raises(IntegrityError):
        verify_revision(partial, content.digest)


@pytest.mark.parametrize("corrupt", [False, True])
def test_requested_files_and_complete_fetch(*, corrupt: bool) -> None:
    """Unused bytes are deferred; requested bytes must match the original manifest."""
    original = content_response()
    partial = replace(original, files=RevisionFiles(tuple(f for f in original.files.files if f.path != SUPPORT)))
    reads = []

    def fetch(uri: CraftUri) -> FetchResult:
        return replace(partial, uri=uri)

    def fetch_file(uri: CraftUri, path: str) -> File:
        reads.append((uri, path))
        return File(path, b"Corrupt" if corrupt else original.files.get(path).content)

    backend = StaticBackend(BackendOperations(fetch=fetch, fetch_file=fetch_file), UriPrefixAddressing("csp+https://"))
    client = Client(backend, MemoryIndexState())
    content = client.fetch_content(URI).for_use()
    assert reads == []
    assert not isinstance(content, VerifiedRevision)
    pinned = CraftUri(STORE, URI.id, content.digest)
    if corrupt:
        with pytest.raises(IntegrityError):
            client.fetch_content(pinned, files=(SUPPORT,))
        with pytest.raises(IntegrityError):
            client.fetch(pinned)
    else:
        requested = client.fetch_content(pinned, files=(SUPPORT,)).for_use()
        assert requested.files.get(SUPPORT) == original.files.get(SUPPORT)
        assert isinstance(client.fetch(pinned).for_use(), VerifiedRevision)
    assert all(uri == pinned and path == SUPPORT for uri, path in reads)
    with pytest.raises(OperationError):
        client.fetch_content(pinned, files=("references/unlisted.txt",))


@pytest.mark.parametrize(
    ("original_bytes", "cached_bytes"),
    [(b"Support", b"Support"), (b"", b""), (b"Support", None), (b"Support", b"Corrupt")],
)
def test_cached_requested_bytes_use_the_selected_pin_and_manifest(
    original_bytes: bytes, cached_bytes: bytes | None
) -> None:
    """Cache hits and misses share the selected revision's integrity checks."""
    original = content_response(support=original_bytes)
    partial = replace(original, files=RevisionFiles(tuple(f for f in original.files.files if f.path != SUPPORT)))
    pinned = CraftUri(STORE, URI.id, original.index.default_revision_digest)
    reads = []
    downloads = []

    def cached_file(uri: CraftUri, path: str, maximum: int) -> bytes | None:
        reads.append((uri, path, maximum))
        return cached_bytes

    def download(uri: CraftUri, path: str) -> File:
        downloads.append((uri, path))
        return original.files.get(path)

    backend = StaticBackend(
        BackendOperations(fetch=lambda uri: replace(partial, uri=uri), fetch_file=download),
        UriPrefixAddressing("csp+https://"),
    )
    client = Client(backend, MemoryIndexState())
    if cached_bytes is not None and cached_bytes != original_bytes:
        with pytest.raises(IntegrityError):
            client.fetch_content(URI, files=(SUPPORT,), cached_file=cached_file)
    else:
        content = client.fetch_content(URI, files=(SUPPORT,), cached_file=cached_file).for_use()
        assert content.files.get(SUPPORT).content == original_bytes
    assert reads == [(pinned, SUPPORT, len(original_bytes))]
    assert downloads == ([(pinned, SUPPORT)] if cached_bytes is None else [])


@pytest.mark.parametrize("path", ["../escape", "references/unlisted.txt"])
def test_invalid_file_requests_do_not_read_the_cache(path: str) -> None:
    """Reject unsafe or unlisted paths before consulting local bytes."""
    original = content_response()
    backend = StaticBackend(
        BackendOperations(fetch=lambda uri: replace(original, uri=uri)), UriPrefixAddressing("csp+https://")
    )
    with pytest.raises((InvalidDataError, OperationError)):
        Client(backend, MemoryIndexState()).fetch_content(
            URI, files=(path,), cached_file=lambda *_: pytest.fail("unexpected cache read")
        )


def test_inline_requested_files_do_not_read_the_cache() -> None:
    """Prefer backend-supplied files over an unnecessary cache lookup."""
    original = content_response()
    backend = StaticBackend(
        BackendOperations(fetch=lambda uri: replace(original, uri=uri)), UriPrefixAddressing("csp+https://")
    )
    content = Client(backend, MemoryIndexState()).fetch_content(
        URI, files=(SUPPORT,), cached_file=lambda *_: pytest.fail("unexpected cache read")
    )
    assert content.revision.files.get(SUPPORT) == original.files.get(SUPPORT)


def test_wire_accepts_backend_verified_projections_without_source_reads() -> None:
    """Parsed manifest, metadata and body are usable without retrieving source files."""
    original = content_response()
    projection = fetch_projection(original)
    result = decode_fetch_content(projection, URI)
    assert isinstance(result.content, CraftContent)
    assert result.content.digest == original.index.default_revision_digest
    assert result.content.text == "Retry carefully.\n"
    assert set(result.content.files.files) == {
        original.files.get("CRAFT.md"),
        original.files.get("craft_manifest.json"),
    }
    assert set(result.content.manifest.files) == {"CRAFT.md", SUPPORT}


@pytest.mark.parametrize("fault", ["metadata-id", "boolean-size", "missing-entrypoint", "unsafe-path", "body"])
def test_wire_rejects_invalid_content_projections(fault: str) -> None:
    """Backend trust does not bypass identity, shape, path or document validation."""
    projection = fetch_projection(content_response())
    craft = projection["craft"]["revision"]
    if fault == "metadata-id":
        craft["metadata"]["id"] = "craft_30c8df95ex9xqs8cb9pxsdmx4p"
    elif fault == "boolean-size":
        craft["manifest"]["craft_document"]["size"] = True
    elif fault == "missing-entrypoint":
        del craft["manifest"]["craft_document"]
    elif fault == "unsafe-path":
        craft["manifest"]["assets"]["../escape"] = craft["manifest"]["assets"][SUPPORT]
    else:
        craft["content"]["text"] = "{{csp_pref.undeclared}}"
    with pytest.raises(InvalidDataError):
        decode_fetch_content(projection, URI)


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
@pytest.mark.parametrize("body", ["", "\n# Heading\n\n---\n\nRetry café.  \n\n"])
def test_body_projection_preserves_source_whitespace(line_ending: str, body: str) -> None:
    """Body projection preserves empty content, delimiters, Unicode and source line endings."""
    original = response()
    source = fetch_projection(original)["craft"]["revision"]["metadata"]
    raw = encode_craft_document(source, body.replace("\n", line_ending))
    revision = build_canonical_revision(
        RevisionFiles((File("CRAFT.md", raw),)), media_types={"CRAFT.md": "text/markdown"}
    )
    selected = revision.digest
    index = original.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    original = replace(original, index=encode_index(index, STORE), files=revision.files)
    projection = fetch_projection(original)
    assert projection["craft"]["revision"]["content"] == {"text": body.replace("\n", line_ending)}
    fetched = decode_fetch_content(projection, URI)
    working = fetched.content.materialize()
    header, generated_body, _ = split_craft_document(working.get("CRAFT.md").content)
    assert generated_body == body.replace("\n", line_ending)
    assert parse_metadata(header) == fetched.content.metadata
    assert fetched.content.digest == selected
    assert working.get("CRAFT.md").content == raw
    assert verify_content(working, selected).digest == selected


@pytest.mark.parametrize("missing", [False, True])
def test_partial_reader_preserves_document_error_context(*, missing: bool) -> None:
    """Entrypoint reads retain typed resource context before any attachment retrieval."""
    snapshot, original = file_store_snapshot()
    prefix = revision_root(original.uri.id, original.index.default_revision_digest)
    path = prefix + "CRAFT.md"
    if missing:
        del snapshot.files[path]
    else:
        snapshot.files[path] = replace(snapshot.files[path], content=b"corrupt")
    with pytest.raises(InvalidStoredDataError) as error:
        snapshot.reader().content(original.index, original.index.default_revision_digest)
    assert error.value.resource == Resource(kind=ResourceKind.CRAFT_METADATA, path="CRAFT.md")


def test_portable_reader_ignores_missing_unrequested_attachment() -> None:
    """The content path does not enumerate or load supporting bytes."""
    original = content_response()
    prefix = revision_root(URI.id, original.index.default_revision_digest)
    reads = []

    def entries() -> dict:
        pytest.fail("entrypoint retrieval enumerated attachment paths")

    def read(path: str, maximum: int, expected_size: int | None = None) -> File:
        relative = path.removeprefix(prefix)
        assert relative != SUPPORT
        file = original.files.get(relative)
        assert len(file.content) <= maximum
        assert expected_size is None or len(file.content) == expected_size
        reads.append(relative)
        return replace(file, path=path)

    content = FileStoreReader(STORE, entries, read).content(original.index, original.index.default_revision_digest)
    assert reads == ["craft_manifest.json", "CRAFT.md"]
    assert content.files.get("CRAFT.md").content == original.files.get("CRAFT.md").content
