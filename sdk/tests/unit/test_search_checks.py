"""Portable checks reject broken search implementations against known fixtures."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import OTHER_ID, STORE, URI, BackendStub, response

from csp_sdk.backend import (
    BackendOperations,
    MetadataMatch,
    SearchHit,
    SearchQuery,
    SearchRequest,
    SearchResult,
    StoreSearchHit,
    StoreSearchRequest,
    UriPrefixAddressing,
)
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model import CraftUri, StoreUri
from csp_sdk.model.catalog import parse_search_summary, parse_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import catalog_entry, verify_revision
from csp_sdk.testing import check_search, check_store_search
from csp_sdk.toolbox.literal_search import LiteralSearch


def search_fixture() -> tuple[SearchRequest, SearchResult]:
    """Build metadata evidence from independent published revision bytes."""
    fetched = response()
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)
    entry = parse_summary(dump(catalog_entry(str(STORE), fetched.index, revision)))
    request = SearchRequest(stores=(STORE,), query=SearchQuery("bound"), target="metadata")
    hit, skipped = LiteralSearch(request).scan(entry)
    assert hit is not None
    return request, SearchResult((hit,), skipped)


def other_hit(hit: SearchHit) -> SearchHit:
    """Supply a second valid fixture identity with otherwise identical metadata."""
    data = load(hit.craft.raw, "search fixture")
    data.update(id=OTHER_ID, uri=str(CraftUri(STORE, OTHER_ID)))
    return replace(hit, craft=parse_search_summary(dump(data)))


def test_search_fixture_contract() -> None:
    """A supported search validates evidence and returns metadata for caller assertions."""
    request, result = search_fixture()
    backend = BackendOperations(fetch=Mock(), search=lambda _: result)

    checked = check_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), request, (URI,))

    assert checked.hits[0].craft.name == "retry-helper"
    assert checked.skipped == ()
    assert checked.errors == ()


@pytest.mark.parametrize("fault", ["empty", "identity", "duplicate", "metadata", "evidence", "scope", "limit"])
def test_search_contract_rejects_broken_backend(fault: str) -> None:
    """Known identities prevent empty successes; shared validation enforces protocol semantics."""
    request, result = search_fixture()
    hit = result.hits[0]
    expected = (URI,)
    if fault == "empty":
        result = SearchResult()
    elif fault == "identity":
        expected = (CraftUri(STORE, OTHER_ID),)
    elif fault == "duplicate":
        result = replace(result, hits=(hit, hit))
    elif fault == "metadata":
        result = replace(result, hits=(replace(hit, craft=replace(hit.craft, name="wrong")),))
    elif fault == "evidence":
        result = replace(result, hits=(replace(hit, matches=(MetadataMatch("description", "unrelated"),)),))
    elif fault == "scope":
        request = replace(request, stores=(StoreUri("csp+https://github.com/alice/other"),))
    else:
        second = other_hit(hit)
        result = replace(result, hits=(second, hit))
        request = replace(request, limit=1)
        expected = (second.craft.uri, URI)
    backend = BackendOperations(fetch=Mock(), search=lambda _: result)

    with pytest.raises(InvalidDataError):
        check_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), request, expected)


def test_search_contract_requires_expected_order() -> None:
    """Fixture identities include protocol ordering rather than only set membership."""
    request, result = search_fixture()
    first = other_hit(result.hits[0])
    result = replace(result, hits=(first, *result.hits))
    backend = BackendOperations(fetch=Mock(), search=lambda _: result)

    with pytest.raises(InvalidDataError):
        check_search(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), request, (URI, first.craft.uri)
        )


def test_store_search_fixture_contract() -> None:
    """A supplied prefix and known candidate location pass without requiring other optional operations."""
    backend = BackendOperations(fetch=Mock(), search_stores=lambda _: (StoreSearchHit(STORE),))

    assert check_store_search(
        BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")),
        StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/"),
        (STORE,),
    ) == (StoreSearchHit(STORE),)


@pytest.mark.parametrize("fault", ["empty", "identity", "duplicate", "scope", "limit"])
def test_store_search_contract_rejects_broken_backend(fault: str) -> None:
    """Known store fixtures expose omissions, invalid scope, duplicates and exceeded bounds."""
    request = StoreSearchRequest(store_uri_prefix="csp+https://github.com/alice/")
    stores = (STORE,)
    expected = stores
    other = StoreUri("csp+https://github.com/alice/other")
    if fault == "empty":
        stores = ()
    elif fault == "identity":
        stores = (other,)
    elif fault == "duplicate":
        stores = (STORE, STORE)
    elif fault == "scope":
        request = replace(request, store_uri_prefix="csp+https://github.com/bob/")
    else:
        request = replace(request, limit=1)
        stores = (other, STORE)
        expected = stores
    backend = BackendOperations(fetch=Mock(), search_stores=lambda _: tuple(StoreSearchHit(store) for store in stores))

    with pytest.raises(InvalidDataError):
        check_store_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), request, expected)


def test_empty_store_search_is_checked_against_explicit_expectations() -> None:
    """Callers can deliberately verify an empty fixture without masking expected matches."""
    backend = BackendOperations(fetch=Mock(), search=lambda _: SearchResult(), search_stores=lambda _: ())

    assert (
        check_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), SearchRequest(), ())
        == SearchResult()
    )
    assert (
        check_store_search(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), StoreSearchRequest(), ()
        )
        == ()
    )


def test_unsupported_operations_cannot_pass_contract_checks() -> None:
    """Missing optional operations fail explicitly rather than skipping checks."""
    backend = BackendOperations(fetch=Mock())

    with pytest.raises(ValueError, match="requires search"):
        check_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), SearchRequest(), ())
    with pytest.raises(ValueError, match="requires search_stores"):
        check_store_search(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), StoreSearchRequest(), ()
        )


def test_store_search_failure_cannot_pass_as_empty_success() -> None:
    """Backend errors propagate to the test runner rather than becoming empty results."""
    unavailable = Mock(side_effect=UnavailableError("fixture unavailable"))
    backend = BackendOperations(fetch=Mock(), search=unavailable, search_stores=unavailable)

    with pytest.raises(OperationError, match="fixture unavailable"):
        check_search(BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), SearchRequest(), ())
    with pytest.raises(OperationError, match="fixture unavailable"):
        check_store_search(
            BackendStub(backend, addressing=UriPrefixAddressing("csp+https://")), StoreSearchRequest(), ()
        )
