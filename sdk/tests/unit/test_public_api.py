"""Integration imports available to SDK consumers and backend authors."""

import pytest
from pydantic import TypeAdapter, ValidationError

from csp_sdk.backend import (
    BackendOperations,
    ContentMatch,
    FetchResult,
    MetadataMatch,
    ResolveResult,
    ResultLimit,
    SearchFailure,
    SearchHit,
    SearchRequest,
    SearchResult,
    SkippedContent,
)
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model import CraftUri, Name, RevisionFiles, StoreUri, UserUri, VerifiedRevision, verify_revision
from csp_sdk.server import serve_streams
from csp_sdk.testing import check_retrieval


def test_public_integration_types() -> None:
    """Public entry points expose the types needed to compose an integration."""
    store = StoreUri("csp+demo://example/store")
    assert SearchRequest(stores=(store,)).stores == (store,)
    assert CraftUri.parse("csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq").store == store
    assert MemoryIndexState().get(store, "craft_4z3gq4mysx9j79mr9dby5grfgq") is None
    assert all(
        callable(value)
        for value in (
            BackendOperations,
            ContentMatch,
            FetchResult,
            MetadataMatch,
            ResolveResult,
            ResultLimit,
            SearchFailure,
            SearchHit,
            SearchResult,
            SkippedContent,
            serve_streams,
            Client,
            RevisionFiles,
            VerifiedRevision,
            verify_revision,
            check_retrieval,
        )
    )


@pytest.mark.parametrize(
    ("annotation", "valid", "invalid"),
    [(Name, "shared-name__variant", "shared_name"), (UserUri, "id.example.com/Alice", "alice")],
)
def test_public_document_scalars(annotation: object, valid: str, invalid: str) -> None:
    """Application models reuse canonical scalar checks and JSON serialization."""
    adapter = TypeAdapter(annotation)
    assert adapter.validate_python(valid) == valid
    assert adapter.validate_json(adapter.dump_json(valid)) == valid
    with pytest.raises(ValidationError):
        adapter.validate_python(invalid)
