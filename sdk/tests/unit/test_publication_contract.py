"""Publication contract checks compare acknowledgements with committed state."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import LATER, STORE, URI, BackendStub, response

from csp_sdk.backend import BackendOperations, MutationResult, UriPrefixAddressing
from csp_sdk.model import StoreUri, encode_index
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.testing import check_publish


@pytest.mark.parametrize(
    "fault",
    [None, "stored-index", "stored-identity", "extra-revision", "deprecated", "revoked", "source"],
)
def test_publication_contract_reads_back_acknowledged_state(fault: str | None) -> None:
    """Valid bytes do not excuse an acknowledgement that contradicts publication state."""
    published = response()
    document = published.index.document()
    if fault == "extra-revision":
        document["revisions"]["sha256:" + "b" * 64] = {"published_at": document["updated_at"], "by": "github.com/other"}
    elif fault in {"deprecated", "revoked"}:
        target = document if fault == "deprecated" else document["revisions"][published.index.default_revision_digest]
        target[fault] = {"at": document["updated_at"], "by": "github.com/other", "reason": "Unrequested"}
    elif fault == "source":
        document["revisions"][published.index.default_revision_digest]["source"] = (
            f"csp+https://github.com/other/store#{URI.id}@{published.index.default_revision_digest}"
        )
    result = MutationResult(URI, published.index.default_revision_digest, encode_index(document, STORE))
    if fault == "stored-index":
        document = {**published.index.document(), "updated_at": "2026-09-23T13:07:00.000Z"}
        published = replace(published, index=encode_index(document, STORE))
    elif fault == "stored-identity":
        published = replace(published, uri=replace(URI, store=StoreUri("csp+https://github.com/other/store")))
    else:
        published = replace(published, index=replace(published.index, raw=json.dumps(document, indent=2).encode()))
    read = Mock(return_value=replace(published, uri=replace(published.uri, digest=result.revision)))
    operations = BackendOperations(fetch=read, publish=Mock(return_value=result))
    backend = BackendStub(operations, addressing=UriPrefixAddressing("csp+https://"))
    if fault is None:
        assert (
            check_publish(
                backend,
                backend,
                URI,
                published.files,
                "github.com/publisher",
            ).digest
            == result.revision
        )
    else:
        with pytest.raises(InvalidDataError):
            check_publish(
                backend,
                backend,
                URI,
                published.files,
                "github.com/publisher",
            )


def test_publication_contract_accepts_server_times_and_equivalent_encoding() -> None:
    """Creation checks retain server-owned timestamps and permit equivalent JSON formatting."""
    published = response(stamp=LATER)
    document = published.index.document()
    index = replace(published.index, raw=json.dumps(document, indent=2).encode())
    result = MutationResult(URI, index.default_revision_digest, index)
    read = Mock(return_value=replace(published, uri=replace(URI, digest=result.revision), index=index))
    operations = BackendOperations(fetch=read, publish=Mock(return_value=result))
    backend = BackendStub(operations, addressing=UriPrefixAddressing("csp+https://"))
    assert (
        check_publish(
            backend,
            backend,
            URI,
            published.files,
            "github.com/publisher",
        ).digest
        == result.revision
    )
