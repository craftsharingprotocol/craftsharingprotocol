"""Public result encoders preserve the RPC documents used by application adapters."""

import json

import pytest
from helpers import response, store_metadata

from csp_sdk.backend import MutationResult, ResolveResult, StoreAudience
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc.wire import decode_mutation, decode_resolve, encode_mutation, encode_resolve


def test_mutation_round_trip_preserves_the_committed_index() -> None:
    """Write responses preserve the full index and its digest."""
    fetched = response()
    result = MutationResult(fetched.uri, fetched.index.default_revision_digest, fetched.index)

    document = encode_mutation(result)

    assert document == {"craft": {"index": fetched.index.document(), "index_digest": fetched.index.digest}}
    decoded = decode_mutation(document, result.uri)
    assert decoded.index == result.index
    assert decoded.revision == result.revision


def test_mutation_rejects_a_digest_outside_the_committed_index() -> None:
    """An encoder cannot report an uncommitted revision as the mutation result."""
    fetched = response()
    result = MutationResult(fetched.uri, "sha256:" + "f" * 64, fetched.index)
    with pytest.raises(InvalidDataError):
        encode_mutation(result)


@pytest.mark.parametrize("scope", [None, "personal", "shared", "organization", "public"])
def test_resolution_preserves_canonical_metadata_and_reviewed_digest(scope: str | None) -> None:
    """Resolve JSON omits document version while preserving metadata values."""
    store = StoreUri("csp+https://github.com/Acme/Crafts")
    metadata = store_metadata(store)
    audience = None if scope is None else StoreAudience(scope=scope)
    result = ResolveResult(metadata, audience)

    document = encode_resolve(result)

    assert document == {
        "store": {
            "metadata": {key: value for key, value in json.loads(metadata).items() if key != "csp_spec"},
            "metadata_digest": result.store_metadata_digest,
            **({"audience": {"scope": scope}} if scope is not None else {}),
        },
    }
    assert json.loads(decode_resolve(document)) == json.loads(metadata)
