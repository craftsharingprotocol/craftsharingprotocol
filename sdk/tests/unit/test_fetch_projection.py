"""Readable Craft projections retain revision identity and independent store state."""

import json
from dataclasses import replace

import pytest
from helpers import (
    ID,
    OTHER_ID,
    STORE,
    URI,
    BackendStub,
    RpcResolution,
    build_revision,
    fetch_projection,
    response,
)

from csp_sdk.backend import BackendOperations, UriPrefixAddressing
from csp_sdk.model import encode_index
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import decode_fetch, project_fetch

INVALID_STORED_DATA = 1008


def test_historical_revision_keeps_its_name() -> None:
    """A pinned revision retains its metadata while publication describes the current store."""
    original = response()
    selected = original.index.default_revision_digest
    index = original.index.document()
    current = "sha256:" + "0" * 64
    index["default_revision_digest"] = current
    index["deprecated"] = {"at": index["updated_at"], "by": "github.com/alice", "reason": "Superseded"}
    index["revisions"][current] = dict(index["revisions"][selected])
    pinned = CraftUri(STORE, ID, selected)
    result = replace(original, uri=pinned, index=encode_index(index, STORE))
    projection = project_fetch(result)
    assert projection == fetch_projection(result)
    assert projection["craft"]["revision"]["manifest"] == json.loads(result.files.get("craft_manifest.json").content)
    assert set(projection) == {"craft"}
    assert set(projection["craft"]) == {"revision", "index", "index_digest"}
    assert "files" not in projection["craft"]["revision"]["content"]
    assert projection["craft"]["revision"]["content"] == {"text": "Retry carefully.\n"}
    assert projection["craft"]["revision"]["metadata"]["csp_spec"] == "0.19.0"
    assert projection["craft"]["revision"]["digest"] == selected
    assert projection["craft"]["revision"]["metadata"]["name"] == "retry-helper"
    assert projection["craft"]["index"]["default_revision_digest"] == current
    assert projection["craft"]["index"] == index
    reads = []

    def read_file(uri: CraftUri, path: str) -> File:
        reads.append(uri)
        return result.files.get(path)

    decoded = decode_fetch(projection, pinned, read_file)
    assert decoded.index.document() == index
    assert all(uri == pinned for uri in reads)


@pytest.mark.parametrize(
    "fault", ["identity", "index-identity", "boolean-size", "missing-file", "supporting-text", "manifest"]
)
def test_misleading_projection_is_not_accepted(fault: str) -> None:
    """Identity, JSON types, complete inventory and entrypoint-only text are enforced."""
    files, selected = build_revision(extra=(File("references/reference.md", b"Reference"),))
    original = response()
    index = original.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    result = replace(original, files=files, index=encode_index(index, STORE))
    projection = fetch_projection(result)
    inventory = projection["craft"]["revision"]["manifest"]["assets"]
    if fault == "identity":
        projection["craft"]["revision"]["metadata"]["id"] = OTHER_ID
    elif fault == "index-identity":
        projection["craft"]["index"]["id"] = OTHER_ID
    elif fault == "boolean-size":
        projection["craft"]["revision"]["manifest"]["craft_document"]["size"] = True
    elif fault == "missing-file":
        inventory.pop("references/reference.md")
    elif fault == "manifest":
        projection["craft"]["revision"]["manifest"]["csp_spec"] = "0.2.0"
    else:
        inventory["references/reference.md"]["text"] = "Unexpected instructions"
    with pytest.raises((InvalidDataError, IntegrityError)):
        decode_fetch(projection, URI, lambda _uri, path: files.get(path))


@pytest.mark.parametrize(
    "location", [("craft", "revision", "manifest"), ("craft", "revision", "metadata"), ("craft", "index")]
)
def test_fetch_requires_the_returned_document_version(location: tuple[str, ...]) -> None:
    """Each document supplies its own version for validation."""
    projection = fetch_projection(response())
    document = projection
    for field in location:
        document = document[field]
    del document["csp_spec"]
    with pytest.raises(InvalidDataError):
        decode_fetch(projection, URI, lambda _uri, path: response().files.get(path))


def test_inventory_order_does_not_select_the_entrypoint() -> None:
    """Inventory order does not change which document contains inline text."""
    files, selected = build_revision(
        extra=(File("AAA/support.md", b"Supporting material"), File("ZZZ/support.md", b"More material"))
    )
    original = response()
    index = original.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    result = replace(original, files=files, index=encode_index(index, STORE))
    projection = fetch_projection(result)
    manifest = projection["craft"]["revision"]["manifest"]
    manifest["assets"] = dict(reversed(manifest["assets"].items()))
    assert projection["craft"]["revision"]["content"]["text"] == "Retry carefully.\n"
    decoded = decode_fetch(projection, URI, lambda _uri, path: files.get(path))
    assert decoded.index.default_revision_digest == selected


@pytest.mark.parametrize("fault", ["id", "default_revision_digest"])
def test_projection_validates_original_index_bytes(fault: str) -> None:
    """Typed attributes cannot hide invalid identity or selection in authoritative bytes."""
    original = response()
    document = original.index.document()
    document[fault] = OTHER_ID if fault == "id" else "sha256:" + "0" * 64
    result = replace(original, index=replace(original.index, raw=dump(document)))
    with pytest.raises(InvalidDataError):
        project_fetch(result)


def test_file_fallback_rejects_revision_absent_from_raw_index() -> None:
    """File retrieval uses authoritative publication bytes before serving a revision."""
    original = response()
    document = original.index.document()
    other = "sha256:" + "0" * 64
    document["revisions"] = {other: document["revisions"][document["default_revision_digest"]]}
    document["default_revision_digest"] = other
    pinned = CraftUri(STORE, ID, original.index.default_revision_digest)
    result = replace(original, uri=pinned, index=replace(original.index, raw=dump(document)))
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=lambda _uri: result, resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+https://"),
        )
    )
    with pytest.raises(RpcError) as error:
        dispatcher.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(pinned), "path": "references/example.md"})
    assert error.value.code == INVALID_STORED_DATA
