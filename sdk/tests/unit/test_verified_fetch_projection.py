"""Independently verify exact Craft bytes from a Fetch projection."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import RPC_URI, RpcRetrieval

from csp_sdk.backend import FetchResult
from csp_sdk.client.stdio import RpcRetrieval as RemoteRetrieval
from csp_sdk.model import encode_index
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, encode_craft_document
from csp_sdk.model.errors import IntegrityError
from csp_sdk.model.revision import File, RevisionFiles, build_authored_revision
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import decode_fetch_source, project_fetch


@pytest.fixture
def canonical_fetch() -> FetchResult:
    """Project a canonically published one-file Craft with metadata requiring lossless JSON parsing."""
    original = RpcRetrieval().fetch(RPC_URI)
    fields = project_fetch(original)["craft"]["revision"]["metadata"]
    fields["writer-test"] = ["a\u0085b", 1e-7]
    revision = build_authored_revision(
        RevisionFiles((File(CRAFT_DOCUMENT_FILENAME, encode_craft_document(fields, "Retry carefully.\r\n")),))
    )
    index = original.index.document()
    index["revisions"] = {revision.digest: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = revision.digest
    return replace(original, index=encode_index(index, RPC_URI.store), files=revision.files)


def test_canonical_revision_verifies_in_one_rpc(canonical_fetch: FetchResult) -> None:
    """One response is enough to verify every byte of a one-file canonical revision."""
    canonical_fetch = replace(canonical_fetch, browser_url="https://viewer.example/crafts/retry-helper")
    session = Mock()
    session.request.return_value = project_fetch(canonical_fetch)

    fetched = RemoteRetrieval(session).fetch(RPC_URI)

    assert fetched.index == canonical_fetch.index
    assert fetched.browser_url == canonical_fetch.browser_url
    assert set(fetched.files.files) == set(canonical_fetch.files.files)
    session.request.assert_called_once_with(Method.CRAFT_FETCH, {"craft_uri": str(RPC_URI)})


def test_noncanonical_manifest_is_rejected(canonical_fetch: FetchResult) -> None:
    """Structured Fetch rejects a manifest digest that cannot be reconstructed."""
    projection = project_fetch(canonical_fetch)
    previous = projection["craft"]["revision"]["digest"]
    selected = "sha256:" + "0" * 64
    projection["craft"]["revision"]["digest"] = selected
    projection["craft"]["index"]["default_revision_digest"] = selected
    projection["craft"]["index"]["revisions"][selected] = projection["craft"]["index"]["revisions"].pop(previous)
    projection["craft"]["index_digest"] = encode_index(projection["craft"]["index"], RPC_URI.store).digest

    with pytest.raises(IntegrityError, match="manifest projection differs"):
        decode_fetch_source(projection, RPC_URI)


def test_wrong_markdown_body_cannot_bind_to_the_published_hash(canonical_fetch: FetchResult) -> None:
    """Verified originals never validate a conflicting projected body."""
    projection = project_fetch(canonical_fetch)
    projection["craft"]["revision"]["content"]["text"] = "Different advice.\n"

    with pytest.raises(IntegrityError):
        decode_fetch_source(projection, RPC_URI)
