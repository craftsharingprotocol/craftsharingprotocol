"""Reusable backend checks without a test-framework dependency."""

from dataclasses import replace

from csp_sdk.backend import Backend, FetchResult
from csp_sdk.backend.addressing import in_scope
from csp_sdk.backend.validation import validate_content_result, validate_fetch_result
from csp_sdk.model import parse_index
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, craft_identity
from csp_sdk.model.publication import check_first_publication, prepare_revision
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, RevisionFiles, VerifiedRevision, inspect_manifest


def _complete_result(retrieval: Backend, uri: CraftUri) -> FetchResult:
    result = retrieval.operations.fetch(uri)
    _, content = validate_content_result(uri, result, store_identity=retrieval.addressing.store_identity)
    manifest = inspect_manifest(content.files.get(CRAFT_MANIFEST_FILENAME), content.digest)
    files = {file.path: file for file in content.files.files}
    for path in manifest.files.keys() - files.keys():
        if retrieval.operations.fetch_file is None:
            raise ValueError("complete retrieval requires fetch_file for missing assets")
        files[path] = retrieval.operations.fetch_file(CraftUri(uri.store, uri.id, content.digest), path)
    return replace(result, files=RevisionFiles(tuple(files.values())))


def check_retrieval(retrieval: Backend, uri: CraftUri) -> VerifiedRevision:
    """Verify a backend's fetch identity, store binding, index, scope, and complete revision."""
    retrieval.addressing.validate_store(uri.store)
    if not in_scope(retrieval.addressing.store_identity(uri.store), retrieval.addressing.scope):
        raise InvalidDataError("scope", "accepted store identity is outside the declared scope")
    _, revision = validate_fetch_result(
        uri, _complete_result(retrieval, uri), store_identity=retrieval.addressing.store_identity
    )
    return revision


def check_publish(
    publisher: Backend,
    retrieval: Backend,
    uri: CraftUri,
    files: RevisionFiles,
    by: str | None = None,
) -> VerifiedRevision:
    """Publish into an isolated test store and verify exact pinned retrieval."""
    if publisher.operations.publish is None:
        raise ValueError("check_publish requires publish")
    publisher.addressing.validate_store(uri.store)
    expected = prepare_revision(files, uri.id)
    result = publisher.operations.publish(uri, files)
    identity = publisher.addressing.store_identity
    index = parse_index(result.index.raw, uri.store, uri.id, store_identity=identity)
    if (
        craft_identity(result.uri, identity) != craft_identity(uri, identity)
        or result.revision != expected.digest
        or index.default_revision_digest != expected.digest
    ):
        raise InvalidDataError("publish", "acknowledgement differs from submitted identity or digest")
    check_first_publication(uri.store, index, expected)
    if by is not None and index.revisions[expected.digest].by != by:
        raise InvalidDataError("publish.index", "publication has the wrong actor")
    if index.deprecated is not None or index.revisions[expected.digest].revoked is not None:
        raise InvalidDataError("publish", "a new publication carries lifecycle state")
    pinned = CraftUri(uri.store, uri.id, expected.digest)
    retrieval.addressing.validate_store(pinned.store)
    stored_index, verified = validate_fetch_result(
        pinned, _complete_result(retrieval, pinned), store_identity=retrieval.addressing.store_identity
    )
    if stored_index.document() != index.document():
        raise InvalidDataError("publish.index", "acknowledgement differs from committed index")
    if {file.path: file for file in verified.files.files} != {file.path: file for file in files.files}:
        raise InvalidDataError("publish.files", "retrieval did not preserve submitted bytes and executable state")
    return verified
