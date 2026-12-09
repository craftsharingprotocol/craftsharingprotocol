"""Update batches retained bytes without weakening revision or history verification."""

import hashlib
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles
from csp_sdk.toolbox.file_store import revision_root
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, make_backend, revision_files, store_tree

from csp_backend_github.factory import BackendFactory


def bundle(*, binary: bool = False, prior: RevisionFiles | None = None) -> RevisionFiles:
    """Create a valid multi-file revision with independently calculated manifest entries."""
    base = revision_files("revised-name" if prior else "initial-name", prior=prior)
    files = [base.get("CRAFT.md")]
    files.extend(File(f"references/text-{i}.txt", f"Reference {i}".encode()) for i in range(12))
    if binary:
        files.append(File("references/payload.bin", b"\xff\x00\r\n"))
    manifest = {
        "csp_spec": "0.19.0",
        "craft_document": {
            "sha256": hashlib.sha256(files[0].content).hexdigest(),
            "size": len(files[0].content),
        },
        "assets": {
            file.path: {
                "sha256": hashlib.sha256(file.content).hexdigest(),
                "size": len(file.content),
                "executable": file.executable,
                "media_type": "application/octet-stream",
            }
            for file in files[1:]
        },
    }
    files.append(File("craft_manifest.json", canonical_json(manifest)))
    return RevisionFiles(tuple(files))


@pytest.mark.parametrize("binary", [False, True])
def test_update_reads_previous_metadata_only(setup_backend: BackendSetup, *, binary: bool) -> None:
    """Metadata reads preserve exact bytes and lifecycle publication history."""
    api, backend = setup_backend
    original = bundle(binary=binary)
    first = backend.operations.publish(URI, original)
    pinned = CraftUri(STORE, ID, first.revision)
    deprecated = backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)
    revoked = backend.operations.revoke(pinned, LifecycleChange("Unsafe"), deprecated.index.digest)
    incoming = bundle(binary=binary, prior=original)
    api.calls.clear()

    result = backend.operations.update(URI, incoming, revoked.index.digest)

    expected_calls = 4
    assert len(api.calls) == expected_calls
    assert not any("/git/blobs/" in path for path, _, _ in api.calls)
    previous_root = revision_root(ID, first.revision)
    attachment_oids = {
        entry["sha"]
        for path, entry in store_tree(api).items()
        if path.startswith(previous_root + "references/") and entry["type"] == "blob"
    }
    reads = [
        body["query"] for path, _, body in api.calls if path == "graphql" and not body["query"].startswith("mutation")
    ]
    assert not any(oid in query for oid in attachment_oids for query in reads)
    assert result.index.deprecated == revoked.index.deprecated
    assert result.index.revisions[first.revision] == revoked.index.revisions[first.revision]
    for uri, files in ((pinned, original), (CraftUri(STORE, ID, result.revision), incoming)):
        fetched = backend.operations.fetch(uri)
        assert {file.path for file in fetched.files.files} == {"CRAFT.md", "craft_manifest.json"}
        for file in files.files:
            assert backend.operations.fetch_file(uri, file.path) == file


@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("object_commit", [False, True])
def test_update_rebuild_requires_valid_catalog_sources(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, renamed: bool, object_commit: bool
) -> None:
    """A stale catalog cannot be rebuilt while authoritative publication data is invalid."""
    api, backend = setup_backend
    if object_commit:
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    created = revision_files("former-name")
    published = backend.operations.publish(URI, created)
    original = revision_files("initial-name", prior=created)
    first = backend.operations.update(URI, original, published.index.digest)
    other = CraftUri(STORE, OTHER_ID)
    backend.operations.publish(other, revision_files("other-name", OTHER_ID))
    stored = api.files("alice/store")
    other_index = f".csp_store/crafts/{OTHER_ID}/craft_index.json"
    stored[other_index] = b"{"
    api.seed("alice/store", stored)
    before = api.repos["alice/store"]["head"]
    incoming = revision_files("new-name" if renamed else "initial-name", prior=original)
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        backend.operations.update(URI, incoming, first.index.digest)
    assert error.value.code == "InvalidStoredData"
    assert api.repos["alice/store"]["head"] == before
    assert api.files("alice/store")[other_index] == b"{"


@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("object_commit", [False, True])
def test_update_preserves_concurrent_publication(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, renamed: bool, object_commit: bool
) -> None:
    """Retry retains both publications even when their revision names match."""
    api, backend = setup_backend
    if object_commit:
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    original = revision_files("initial-name")
    first = backend.operations.publish(URI, original)
    incoming = revision_files("new-name" if renamed else "initial-name", prior=original)
    other = CraftUri(STORE, OTHER_ID)
    api.before_patch = lambda: backend.operations.publish(other, revision_files("new-name", OTHER_ID))

    result = backend.operations.update(URI, incoming, first.index.digest)
    assert backend.operations.fetch(URI).index == result.index
    hits = backend.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("new-name"))).hits
    assert {hit.craft.uri for hit in hits} == ({other, URI} if renamed else {other})


@pytest.mark.parametrize("object_commit", [False, True])
def test_update_rejects_concurrent_target_change(
    setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch, *, object_commit: bool
) -> None:
    """A targeted update cannot overwrite a concurrent lifecycle change."""
    api, backend = setup_backend
    if object_commit:
        monkeypatch.setattr("csp_backend_github.repository.INLINE_COMMIT_BYTES", 1)
    original = revision_files("initial-name")
    first = backend.operations.publish(URI, original)
    api.before_patch = lambda: backend.operations.deprecate(URI, LifecycleChange("Retired"), first.index.digest)

    with pytest.raises(OperationError) as error:
        backend.operations.update(URI, revision_files("initial-name", prior=original), first.index.digest)

    assert error.value.code == "PreconditionFailed"
    assert backend.operations.fetch(URI).index.default_revision_digest == first.revision
    assert backend.operations.fetch(URI).index.deprecated.reason == "Retired"


@pytest.mark.parametrize("fault", ["corrupt", "missing", "extra"])
def test_batched_retained_revision_still_requires_full_verification(setup_backend: BackendSetup, fault: str) -> None:
    """A complete Git inventory cannot substitute for manifest and revision verification."""
    api, backend = setup_backend
    original = bundle()
    first = backend.operations.publish(URI, original)
    second = backend.operations.update(URI, bundle(prior=original), first.index.digest)
    prefix = revision_root(ID, first.revision)
    stored = api.files("alice/store")
    if fault == "corrupt":
        stored[prefix + "references/text-0.txt"] = b"Invalid bytes"
    elif fault == "missing":
        del stored[prefix + "references/text-0.txt"]
    else:
        stored[prefix + "references/unlisted.txt"] = b"Not in manifest"
    api.seed("alice/store", stored)
    before = api.repos["alice/store"]["head"]
    api.calls.clear()

    with pytest.raises(OperationError) as error:
        backend.operations.update(URI, original, second.index.digest)

    assert error.value.code == "InvalidStoredData"
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before
    assert not any(path == "graphql" and body["query"].startswith("mutation") for path, _, body in api.calls)


@pytest.mark.parametrize("filename", ["CRAFT.md", "craft_manifest.json"])
def test_new_revision_requires_verified_previous_metadata(setup_backend: BackendSetup, filename: str) -> None:
    """Previous metadata is bound to exact manifest and complete Craft document bytes."""
    api, backend = setup_backend
    original = bundle(binary=True)
    first = backend.operations.publish(URI, original)
    stored = api.files("alice/store")
    stored[revision_root(ID, first.revision) + filename] += b"tampered"
    api.seed("alice/store", stored)
    before = api.repos["alice/store"]["head"]

    with pytest.raises(OperationError) as error:
        backend.operations.update(URI, bundle(binary=True, prior=original), first.index.digest)

    assert error.value.code == "InvalidStoredData"
    assert not error.value.retryable
    assert api.repos["alice/store"]["head"] == before


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("renamed", [False, True])
def test_retained_revision_cache_skips_network_reads(tmp_path: Path, *, restart: bool, renamed: bool) -> None:
    """Native and verified caches avoid network reads of retained publication bytes."""
    api, backend = make_backend(tmp_path)
    original = bundle()
    first = backend.operations.publish(URI, original)
    backend.operations.search(SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="content"))
    if restart:
        backend = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()

    incoming = bundle(prior=original) if renamed else revision_files("initial-name", prior=original)
    result = backend.operations.update(URI, incoming, first.index.digest)

    expected_calls = 2
    assert len(api.calls) == expected_calls
    assert result.index.revisions[first.revision] == first.index.revisions[first.revision]


def test_update_combines_native_and_batched_files(tmp_path: Path) -> None:
    """A partially retained revision uses local bytes and fetches only the remaining batch."""
    api, backend = make_backend(tmp_path)
    original = bundle()
    first = backend.operations.publish(URI, original)
    backend.operations.fetch_file(CraftUri(STORE, ID, first.revision), "references/text-0.txt")
    next(tmp_path.rglob("CRAFT.md")).unlink()
    restarted = BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()

    result = restarted.operations.update(URI, bundle(prior=original), first.index.digest)

    expected_calls = 3
    assert len(api.calls) == expected_calls
    assert not any("/git/blobs/" in path for path, _, _ in api.calls)
    assert result.index.revisions[first.revision] == first.index.revisions[first.revision]
