"""Portable publication and lifecycle checks on disposable filesystem stores."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from csp_sdk.backend import LifecycleChange, SearchRequest, SearchResult, StaticBackend
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftUri, RevisionFiles
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File
from csp_sdk.testing import (
    check_concurrent_writers,
    check_deprecate,
    check_mutation_rejections,
    check_publication_profile,
    check_publication_validation,
    check_publish,
    check_revoke,
    check_rpc_rejections,
    check_search_follows_changes,
    check_search_ordering,
    check_update,
)
from helpers import ID, OTHER_ID, USER_URI, bundle, metadata, seed

from csp_backend_file.factory import BackendFactory


def test_mutation_contracts(tmp_path: Path) -> None:
    """Use the same SDK checks as other backend adapters for portable behavior."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    uri = CraftUri(store, ID)
    first = bundle()
    check_publish(backend, backend, uri, first, USER_URI)
    updated = check_update(backend, backend, uri, bundle("new-name", prior=first), USER_URI)
    state = LifecycleChange("Review required")
    check_deprecate(backend, backend, uri, state)
    check_revoke(backend, backend, CraftUri(store, ID, updated.revision), state)


def test_mutation_rejections(tmp_path: Path) -> None:
    """Reject stale digests, duplicate or unknown identities, and misplaced revision pins."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    files = bundle()
    backend.operations.publish(CraftUri(store, ID), files)
    check_mutation_rejections(
        backend,
        backend,
        CraftUri(store, ID),
        files,
        USER_URI,
        absent=(CraftUri(store, OTHER_ID), bundle("other-craft", OTHER_ID)),
    )


def test_rpc_rejections(tmp_path: Path) -> None:
    """Keep canonical codes and failed-lookup details on the wire for invalid requests."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    files = bundle()
    backend.operations.publish(CraftUri(store, ID), files)
    check_rpc_rejections(
        backend, CraftUri(store, ID), files, USER_URI, (CraftUri(store, OTHER_ID), bundle("other-craft", OTHER_ID))
    )


def test_concurrent_writers(tmp_path: Path) -> None:
    """Commit unrelated publications together and reject stale writes to the same index."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    check_concurrent_writers(backend, backend, store, bundle)


@pytest.mark.parametrize("fault", ["swallowed-stale-update", "lost-publication"])
def test_concurrent_writers_detect_faults(tmp_path: Path, fault: str) -> None:
    """Hiding a rejection or losing a commit must fail the check."""
    store = seed(tmp_path)
    real = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)

    def publish(uri: CraftUri, files: RevisionFiles, source: CraftUri | None = None) -> object:
        if fault == "lost-publication" and metadata(files)["name"] == "parallel-0":
            return None
        return real.operations.publish(uri, files, source)

    def update(uri: CraftUri, files: RevisionFiles, expected: str, source: CraftUri | None = None) -> object:
        try:
            return real.operations.update(uri, files, expected, source)
        except OperationError as error:
            if fault == "swallowed-stale-update" and error.code == "PreconditionFailed":
                return None
            raise

    backend = StaticBackend(replace(real.operations, publish=publish, update=update), real.addressing)
    expected = {
        "swallowed-stale-update": "exactly one stale concurrent update",
        "lost-publication": "Craft is not published",
    }
    with pytest.raises((InvalidDataError, OperationError), match=expected[fault]):
        check_concurrent_writers(backend, real, store, bundle)


def test_search_ordering(tmp_path: Path) -> None:
    """Portable relevance selection precedes the filesystem backend's result bound."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    check_search_ordering(backend, store, bundle)


def test_search_follows_changes(tmp_path: Path) -> None:
    """Committed publication, rename, deprecation, and revocation reach search."""
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    check_search_follows_changes(backend, backend, store, bundle)


@pytest.mark.parametrize("fault", ["stale-catalog", "hidden-deprecated"])
def test_search_follows_changes_detects_faults(tmp_path: Path, fault: str) -> None:
    """A search that serves a stale catalog or hides deprecated Crafts must fail the check."""
    store = seed(tmp_path)
    real = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    served: dict[SearchRequest, SearchResult] = {}

    def search(request: SearchRequest) -> SearchResult:
        if fault == "stale-catalog" and request in served:
            return served[request]
        result = real.operations.search(request)
        if fault == "hidden-deprecated":
            active = tuple(hit for hit in result.hits if real.operations.fetch(hit.craft.uri).index.deprecated is None)
            result = replace(result, hits=active)
        served[request] = result
        return result

    backend = StaticBackend(replace(real.operations, search=search), real.addressing)
    with pytest.raises(InvalidDataError, match="search differs from expected"):
        check_search_follows_changes(real, backend, store, bundle)


def test_publication_validation_parity(tmp_path: Path) -> None:
    """File and Git backends execute the same portable corruption/error boundary checks."""
    original = bundle()
    store = seed(tmp_path)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    uri = CraftUri(store, ID)
    replacement = bundle("replacement", prior=original)
    first = check_publication_profile(backend, uri, original, replacement)

    @contextmanager
    def corrupt(failure: str) -> Iterator[None]:
        craft = tmp_path / ".csp_store/crafts" / ID
        path = (
            tmp_path / ".csp_store/csp_store.json"
            if failure == "store_metadata"
            else craft / "craft_index.json"
            if failure == "index"
            else craft / "revisions" / first.revision[7:] / "CRAFT.md"
        )
        raw = path.read_bytes()
        mode = path.stat().st_mode
        if failure == "revision":
            path.unlink()
        else:
            path.write_bytes(b"{")
        try:
            yield
        finally:
            path.write_bytes(raw)
            path.chmod(mode)

    check_publication_validation(backend, uri, replacement, bundle("replacement"), corrupt=corrupt)


def test_retained_noncanonical_manifest_cannot_be_selected_again(tmp_path: Path) -> None:
    """Reselecting a retained revision still requires canonical documents."""
    legacy = _legacy_bundle()
    store = seed(tmp_path, legacy)
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    uri = CraftUri(store, ID)
    first = backend.operations.fetch(uri).index
    replacement = backend.operations.update(uri, bundle("replacement", prior=legacy), first.digest)

    with pytest.raises(OperationError) as error:
        backend.operations.update(uri, legacy, replacement.index.digest)
    assert (error.value.code, error.value.reason) == ("InvalidSubmission", "invalid_data")
    assert backend.operations.fetch(uri).index.default_revision_digest == replacement.revision


def _legacy_bundle() -> RevisionFiles:
    original = bundle()
    manifest = File(CRAFT_MANIFEST_FILENAME, original.get(CRAFT_MANIFEST_FILENAME).content + b"\n")
    return RevisionFiles(tuple(manifest if file.path == manifest.path else file for file in original.files))


def test_cross_store_legacy_share_is_rejected_even_with_verified_source(tmp_path: Path) -> None:
    """An unchanged share still requires canonical documents."""
    legacy = _legacy_bundle()
    source_store = seed(tmp_path / "source", legacy)
    destination = CraftUri(seed(tmp_path / "destination"), ID)
    missing = seed(tmp_path / "missing")
    backend = BackendFactory().file(roots=(tmp_path,), user_uri=USER_URI)
    digest = backend.operations.fetch(CraftUri(source_store, ID)).index.default_revision_digest

    for source in (None, CraftUri(missing, ID, digest), CraftUri(source_store, ID, digest)):
        with pytest.raises(OperationError) as error:
            backend.operations.publish(destination, legacy, source)
        assert (error.value.code, error.value.reason) == ("InvalidSubmission", "invalid_data")
