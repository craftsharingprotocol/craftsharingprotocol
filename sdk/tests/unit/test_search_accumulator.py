"""Portable bounded selection across independently searched scopes."""

from dataclasses import replace
from functools import partial
from unittest.mock import patch

import pytest
from helpers import ID, response

from csp_sdk.backend.search import (
    ContentMatch,
    ResultLimit,
    SearchAccumulator,
    SearchFailure,
    SearchHit,
    SearchQuery,
    SkippedContent,
    search_order,
)
from csp_sdk.errors import OperationError
from csp_sdk.model.catalog import parse_search_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import catalog_entry, verify_revision


def hit(owner: str, *, deprecated: bool = False, **metadata: object) -> SearchHit:
    """Build independently validated summaries with controllable source order."""
    store = StoreUri(f"csp+https://github.com/{owner}/store")
    fetched = response(store)
    revision = verify_revision(fetched.files, fetched.index.default_revision_digest)
    data = catalog_entry(str(store), fetched.index, revision)
    del data["default_revision_revoked"]
    if "name" in metadata:
        metadata["default_revision_name"] = metadata.pop("name")
    data.update(metadata)
    data["deprecated"] = deprecated
    return SearchHit(parse_search_summary(dump(data)))


@pytest.mark.parametrize("limit", [True, 0, -1, 1001])
def test_invalid_limit(limit: int) -> None:
    """Reject values outside the protocol bound and booleans masquerading as integers."""
    with pytest.raises(OperationError, match="limit"):
        SearchAccumulator(limit)


def test_orders_complete_scope_and_retains_immutable_snapshots() -> None:
    """A later active hit displaces a deprecated hit even with a smaller URI."""
    selection = SearchAccumulator(2)
    deprecated = hit("alice", deprecated=True)
    bob = hit("bob")
    charlie = hit("charlie")
    selection.add(deprecated)
    selection.add(charlie)
    snapshot = selection.result()
    selection.add(bob)
    assert selection.result().hits == (bob, charlie)
    assert selection.result().skipped == (ResultLimit(),)
    assert snapshot.hits == (charlie, deprecated)
    assert not snapshot.skipped


def test_duplicates_use_canonical_uri_without_conflating_cross_store_identity() -> None:
    """One source occupies one result slot; equal Craft IDs in other stores remain distinct."""
    alice = hit("alice")
    bob = hit("bob")
    selection = SearchAccumulator(2)
    selection.add(alice)
    selection.add(alice)
    selection.add(bob)
    assert alice.craft.uri.id == bob.craft.uri.id == ID
    assert selection.result().hits == (alice, bob)
    assert not selection.result().skipped
    selection.add(hit("charlie"))
    selection.add(hit("charlie"))
    assert selection.result().hits == (alice, bob)
    assert selection.result().skipped == (ResultLimit(),)


def test_merges_truncated_scopes_without_losing_omissions_or_failures() -> None:
    """Local overflow remains visible when its retained hit overlaps a global hit."""
    alice = hit("alice")
    omission = SkippedContent(
        CraftUri(alice.craft.uri.store, ID, alice.craft.default_revision_digest),
        "references/invalid.txt",
        "invalid_utf8",
    )
    scope = SearchAccumulator(1)
    scope.add(alice)
    scope.add(hit("bob"))
    scope.add(None, (omission,))
    selection = SearchAccumulator(1)
    selection.add(alice)
    selection.merge(scope)
    selection.merge(SearchAccumulator(1))
    failure = SearchFailure("Unavailable", StoreUri("csp+https://github.com/charlie/store"))
    result = selection.result((failure,))
    assert result.hits == (alice,)
    assert result.skipped == (ResultLimit(), omission)
    assert result.errors == (failure,)


def test_merge_rejects_mismatched_limits_before_changing_selection() -> None:
    """A smaller source cannot provide enough candidates for a larger selection."""
    selection = SearchAccumulator(2)
    scope = SearchAccumulator(1)
    scope.add(hit("alice"))
    with pytest.raises(OperationError, match="same result limit"):
        selection.merge(scope)
    assert not selection.result().hits


def test_merge_parses_each_candidate_once_and_preserves_existing_duplicates() -> None:
    """Overlapping scopes select the first occurrence with linear summary parsing work."""
    existing = tuple(hit(f"owner{i:02}") for i in range(10, 20))
    incoming = tuple(hit(f"owner{i:02}") for i in range(5, 15))
    selection = SearchAccumulator(10)
    scope = SearchAccumulator(10)
    for original, candidate in zip(existing, incoming, strict=True):
        selection.add(original)
        scope.add(candidate)
    with patch("csp_sdk.backend.search.load", wraps=load) as parse:
        selection.merge(scope)
    result = selection.result()
    assert parse.call_count == 0
    assert result.hits == (*incoming[:5], *existing[:5])
    assert result.hits[5] is existing[0]
    assert result.skipped == (ResultLimit(),)


@pytest.mark.parametrize(
    ("query", "lower", "higher"),
    [
        (SearchQuery("retry timeout"), {"name": "retry"}, {"description": "Retry with a timeout"}),
        (SearchQuery("retry-after"), {"name": "retry-after-example"}, {"name": "retry-after"}),
        (SearchQuery("cache"), {"description": "Cache data"}, {"name": "cache-entries"}),
        (SearchQuery("cache"), {"description": "Cache data"}, {"tags": ["cache"]}),
        (
            SearchQuery("retry timeout"),
            {"description": "Retry", "exclusion_contexts": ["Timeout"]},
            {"description": "Retry", "applicability_contexts": ["Timeout"]},
        ),
        (SearchQuery("Straße café"), {"description": "STRASSE"}, {"description": "STRASSE café"}),
        (SearchQuery("Cache", case_sensitive=True), {"description": "cache"}, {"description": "Cache"}),
    ],
)
def test_metadata_relevance_precedes_uri(query: SearchQuery, lower: dict, higher: dict) -> None:
    """Coverage, exact names and curated fields retain useful later candidates before the limit."""
    first = hit("alice", **{"name": "unrelated", "description": "unrelated", **lower})
    second = hit("zoe", **{"name": "unrelated", "description": "unrelated", **higher})
    selection = SearchAccumulator(1, query=query)
    selection.add(first)
    selection.add(second)
    assert selection.result().hits == (second,)
    assert selection.result().skipped == (ResultLimit(),)


def test_repeated_words_and_casefolded_query_duplicates_add_no_weight() -> None:
    """Repeated boilerplate cannot outrank the same lexical coverage by its frequency."""
    concise = hit("alice", name="plain", description="Cache")
    repeated = hit("zoe", name="plain", description="cache " * 100)
    query = SearchQuery("CACHE cache Cache")
    order = partial(search_order, query=query)
    assert order(concise)[:-1] == order(repeated)[:-1]
    assert sorted((repeated, concise), key=order) == [concise, repeated]


def test_active_status_precedes_relevance_and_browse_keeps_uri_order() -> None:
    """Deprecation remains an independent preference and browsing has no relevance key."""
    active = hit("alice", name="plain", description="Retry")
    deprecated = hit("zoe", deprecated=True, name="retry-timeout", description="Retry timeout")
    assert sorted((deprecated, active), key=partial(search_order, query=SearchQuery("retry timeout"))) == [
        active,
        deprecated,
    ]
    precise = hit("zoe", name="retry-timeout", description="Retry timeout")
    assert sorted((precise, active), key=search_order) == [active, precise]


@pytest.mark.parametrize("text", ["try", "---"])
def test_zero_lexical_scores_keep_substring_and_content_hits(text: str) -> None:
    """Literal eligibility does not depend on a positive metadata relevance score."""
    candidate = replace(
        hit("alice", name="retry-helper", description="A procedure ---"),
        matches=(ContentMatch("notes.txt", 1, 1, text),),
    )
    query = SearchQuery(text, match="phrase")
    assert search_order(candidate, query=query)[1:4] == (0, 0, 0)
    selected = SearchAccumulator(1, query=query)
    selected.add(candidate)
    assert selected.result().hits == (candidate,)


@pytest.mark.parametrize(
    "query",
    [None, SearchQuery("other"), SearchQuery("retry", match="phrase"), SearchQuery("retry", case_sensitive=True)],
)
def test_merge_rejects_different_queries_before_mutation(query: SearchQuery | None) -> None:
    """A scope truncated under another query cannot supply the current query's top results."""
    selected = SearchAccumulator(1, query=SearchQuery("retry"))
    other = SearchAccumulator(1, query=query)
    other.add(hit("alice"))
    with pytest.raises(OperationError, match="same query"):
        selected.merge(other)
    assert selected.result().hits == ()


def test_bounded_scopes_compose_the_global_relevance_selection() -> None:
    """Every scope uses the same key before truncation, independent of arrival order."""
    query = SearchQuery("retry timeout")
    candidates = (
        hit("alice", name="retry", description="Retry"),
        hit("bob", name="procedure", description="Retry timeout"),
        hit("charlie", name="retry-timeout", description="Retry timeout"),
        hit("zoe", name="timeouts", description="Timeout"),
    )
    for partition in ((candidates[:2], candidates[2:]), (candidates[::2], candidates[1::2])):
        selected = SearchAccumulator(2, query=query)
        with patch("csp_sdk.backend.search.search_order", wraps=search_order) as order:
            for group in partition:
                scope = SearchAccumulator(2, query=query)
                for candidate in reversed(group):
                    scope.add(candidate)
                selected.merge(scope)
        assert selected.result().hits == (candidates[2], candidates[1])
        assert selected.result().skipped == (ResultLimit(),)
        assert order.call_count == len(candidates)


def test_canonical_identity_orders_and_deduplicates_without_rewriting_attribution() -> None:
    """A preserved location alias cannot win a tie or consume a second result slot."""

    def identity(store: StoreUri) -> StoreUri:
        return StoreUri(str(store).lower())

    alice = hit("alice")
    alias = hit("Zebra")
    canonical = hit("zebra")
    query = SearchQuery("bound")
    selected = SearchAccumulator(2, query=query, store_identity=identity)
    selected.add(alias)
    selected.add(alice)
    selected.add(canonical)
    assert selected.result().hits == (alice, alias)
    assert selected.result().skipped == ()
    assert str(selected.result().hits[1].craft.uri.store) == "csp+https://github.com/Zebra/store"
    assert search_order(alias, query=query, store_identity=identity) == search_order(
        canonical, query=query, store_identity=identity
    )
    bounded = SearchAccumulator(1, query=query, store_identity=identity)
    bounded.merge_result(selected.result())
    assert bounded.result().hits == (alice,)
    assert bounded.result().skipped == (ResultLimit(),)


def test_merge_compares_identity_policies_without_rejecting_equal_bound_methods() -> None:
    """Cached keys can cross equivalent policy owners but never different identity rules."""

    class Policy:
        def identity(self, store: StoreUri) -> StoreUri:
            return StoreUri(str(store).lower())

    policy = Policy()
    selected = SearchAccumulator(1, store_identity=policy.identity)
    same = SearchAccumulator(1, store_identity=policy.identity)
    original = hit("Zebra")
    same.add(original)
    selected.merge(same)
    assert selected.result().hits == (original,)
    with pytest.raises(OperationError, match="same store identity policy"):
        selected.merge(SearchAccumulator(1))
    assert selected.result().hits == (original,)
