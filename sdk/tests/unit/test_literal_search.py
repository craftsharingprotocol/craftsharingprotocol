"""Literal evidence over independently hashed revisions, including adversarial text."""

import json
from dataclasses import replace

import pytest
from helpers import STORE
from helpers import search_result as sample
from helpers import search_source as source
from pydantic import ValidationError

from csp_sdk.backend.search import (
    MAX_EXCERPT_CHARS,
    ContentMatch,
    MetadataMatch,
    SearchQuery,
    SearchRequest,
    SearchResult,
)
from csp_sdk.backend.validation import validate_search_result
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import File
from csp_sdk.rpc.search_codec import decode_result, encode_result
from csp_sdk.rpc.search_schemas import RESULT, MetadataEvidence
from csp_sdk.toolbox.literal_search import LiteralSearch, prepare_content, store_match


@pytest.mark.parametrize(
    ("text", "terms", "expected"),
    [
        (
            '{"description":"No match. API resilience patterns. Another sentence."}',
            ["API"],
            MetadataMatch("description", "API resilience patterns."),
        ),
        ('{"name":"API patterns"}', ["api"], MetadataMatch("name", "API patterns")),
        ('{"tags":["python","resilience"]}', ["resilience"], MetadataMatch("tags", "resilience")),
        (
            '{"curator":{"uri":"example.com/team","name":"Resilience team"}}',
            ["resilience"],
            MetadataMatch("curator.name", "Resilience team"),
        ),
        (
            '  "description": "API resilience patterns",\n  "tags": [',
            ["API"],
            MetadataMatch("description", "API resilience patterns"),
        ),
        ('"tags": ["resilience", "python"],', ["resilience"], MetadataMatch("tags", "resilience")),
        ('"description": "API resilience', ["API"], MetadataMatch("metadata", '"description": "API resilience')),
        ('"name": "Resilience team",', ["resilience"], MetadataMatch("metadata", '"name": "Resilience team",')),
        (
            'continued \\"description\\": \\"needle\\"',
            ["needle"],
            MetadataMatch("metadata", 'continued \\"description\\": \\"needle\\"'),
        ),
        ('{"description":"Unrelated"}', ["description"], MetadataMatch("metadata", '{"description":"Unrelated"}')),
        (
            '{"description":"Straße resilience patterns."}',
            ["STRASSE"],
            MetadataMatch("description", "Straße resilience patterns."),
        ),
        (
            '{"description":"line one\\nAPI \\"resilience\\""}',
            ["API"],
            MetadataMatch("description", 'line one\nAPI "resilience"'),
        ),
        ('{"description":"\\ud800 needle"}', ["needle"], MetadataMatch("metadata", '{"description":"\\ud800 needle"}')),
        ("", ["api"], None),
        (" \n\t ", ["api"], None),
    ],
)
def test_store_evidence_preserves_fields_and_falls_back_for_partial_json(
    text: str, terms: list[str], expected: MetadataMatch | None
) -> None:
    """Whole values carry field names; ambiguous fragments retain raw context."""
    assert store_match(text, terms) == expected


@pytest.mark.parametrize("padding", ["x", "ß", "😀"])
def test_store_evidence_clips_around_a_late_match_under_unicode_folding(padding: str) -> None:
    """Clipping bounds original characters while retaining the matched text."""
    value = padding * 3000 + " API resilience " + padding * 3000
    match = store_match(json.dumps({"description": value}), ["api"])
    assert match is not None
    assert match.field == "description"
    assert len(match.text) == MAX_EXCERPT_CHARS
    assert "API resilience" in match.text


def test_store_evidence_handles_blank_lines_before_a_partial_member() -> None:
    """Whitespace in an index fragment cannot expand into repeated cross-line scans."""
    text = "\n" * 10000 + '  "description": "API resilience patterns.",'
    assert store_match(text, ["API"]) == MetadataMatch("description", "API resilience patterns.")


@pytest.mark.parametrize("text", ["needle", "STRASSE", "retry.*"])
@pytest.mark.parametrize("sensitive", [False, True])
@pytest.mark.parametrize("target", ["all", "content", "metadata"])
def test_prepared_content_preserves_matching_evidence_and_omissions(text: str, *, sensitive: bool, target: str) -> None:
    """Prepared inputs preserve Unicode folding, line ranges, bounds and skipped files."""
    entry, revision = source(
        File("references/reference.txt", ("Straße needle\n" * 8).encode()),
        File("references/invalid.txt", b"\xff"),
    )
    matcher = LiteralSearch(SearchRequest(query=SearchQuery(text, case_sensitive=sensitive), target=target))
    prepared = prepare_content(revision)
    assert matcher.scan(entry, prepared) == matcher.scan(entry, revision)


@pytest.mark.parametrize("field", ["identity", "digest"])
def test_prepared_content_requires_selected_identity_and_digest(field: str) -> None:
    """Cached text for a different Craft or revision cannot become search evidence."""
    entry, revision = source()
    prepared = replace(prepare_content(revision), **{field: "different"})
    with pytest.raises(InvalidDataError):
        LiteralSearch(SearchRequest(query=SearchQuery("retry"), target="all")).scan(entry, prepared)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"text": ""},
        {"text": " \t\u2003"},
        {"text": "x\ny"},
        {"text": "a" * 1025},
        {"text": "x", "match": "semantic"},
        {"text": "x", "match": "literal"},
        {"text": "x", "case_sensitive": 1},
        {"text": "ﬃ" * 342},
    ],
)
def test_invalid_query(kwargs: dict) -> None:
    """Reject unsupported matching rules and unbounded or ambiguous text."""
    with pytest.raises(OperationError):
        SearchQuery(**kwargs)


def test_query_rejects_the_mode_parameter() -> None:
    """Only the match field selects keyword or phrase matching."""
    with pytest.raises(TypeError):
        SearchQuery("retry", mode="keywords")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": True},
        {"limit": 0},
        {"limit": 1001},
        {"target": "files"},
        {"query": "text"},
        {"stores": ()},
        {"stores": (STORE, STORE)},
        {"tag": ""},
    ],
)
def test_invalid_request(kwargs: dict) -> None:
    """Reject invalid search requests."""
    with pytest.raises(OperationError):
        SearchRequest(**kwargs)


def test_content_only_match_and_browse() -> None:
    """Find payload-only terms and browse without requiring a payload read."""
    entry, revision = source(File("references/reference.txt", b"Before\nRead Retry-After.\nAfter"))
    hit, skipped = LiteralSearch(SearchRequest(query=SearchQuery("retry-after"), target="all")).scan(entry, revision)
    assert hit is not None
    assert not skipped
    assert hit.craft.default_revision_digest == revision.digest
    assert hit.matches == (ContentMatch("references/reference.txt", 2, 2, "Read Retry-After."),)
    browse, skipped = LiteralSearch(SearchRequest()).scan(entry)
    assert browse is not None
    assert browse.matches == ()
    assert not skipped
    absent, _ = LiteralSearch(SearchRequest(query=SearchQuery("retry-after"), target="metadata")).scan(entry)
    assert absent is None


@pytest.mark.parametrize(
    ("text", "sensitive", "found"),
    [
        ("STRASSE", False, True),
        ("STRASSE", True, False),
        ("Straße", True, True),
        ("retry.*", False, False),
        ("needle\tvalue", False, True),
    ],
)
def test_phrase_unicode_and_case(text: str, *, sensitive: bool, found: bool) -> None:
    """Case folding expands Unicode without treating punctuation as regex syntax."""
    entry, revision = source(File("references/reference.txt", "Straße needle\tvalue".encode()))
    hit, _ = LiteralSearch(
        SearchRequest(query=SearchQuery(text, match="phrase", case_sensitive=sensitive), target="all")
    ).scan(entry, revision)
    assert (hit is not None) is found


def test_filters_and_field_boundaries() -> None:
    """Exact filters intersect; phrases cannot match across metadata values."""
    entry, _ = source()
    query = SearchQuery("bound retries")
    hit, _ = LiteralSearch(SearchRequest(query=query, target="metadata", author="github.com/alice")).scan(entry)
    assert hit is not None
    assert isinstance(hit.matches[0], MetadataMatch)
    assert hit.matches[0].field == "description"
    absent, _ = LiteralSearch(SearchRequest(query=query, target="metadata", author="github.com/ALICE")).scan(entry)
    assert absent is None
    absent, _ = LiteralSearch(SearchRequest(query=SearchQuery("helper Bound", match="phrase"), target="metadata")).scan(
        entry
    )
    assert absent is None


@pytest.mark.parametrize(
    ("text", "match", "sensitive", "found"),
    [
        ("missing\tSTRASSE\u2003missing", "keywords", False, True),
        ("missing STRASSE", "keywords", True, False),
        ("missing Straße", "keywords", True, True),
        ("retry timeout", "keywords", False, True),
        ("retry timeout", "phrase", False, False),
        ("retry after\ta timeout", "phrase", False, True),
        ("retry after a timeout", "phrase", False, False),
        ('"retry after\ta timeout"', "phrase", False, False),
        ('"retry" missing', "keywords", False, False),
        ("retry.* timeout.*", "keywords", False, False),
        ("\t", "phrase", False, True),
    ],
)
@pytest.mark.parametrize("prepared", [False, True])
def test_keyword_alternatives_and_exact_phrases(
    text: str, match: str, *, sensitive: bool, found: bool, prepared: bool
) -> None:
    """Whitespace splits alternatives; explicit phrases and punctuation retain literal semantics."""
    entry, revision = source(File("references/reference.txt", "Straße retry after\ta timeout".encode()))
    request = SearchRequest(query=SearchQuery(text, match=match, case_sensitive=sensitive), target="content")
    hit, skipped = LiteralSearch(request).scan(entry, prepare_content(revision) if prepared else revision)
    assert bool(hit) is found
    assert not skipped
    if hit:
        validate_search_result(request, SearchResult(hits=(hit,)))


def test_keywords_match_independent_metadata_values_without_changing_filters() -> None:
    """Any term can match a searchable value while exact filters still intersect."""
    entry, _ = source()
    request = SearchRequest(query=SearchQuery("missing helper Bound"), author="github.com/alice")
    hit, _ = LiteralSearch(request).scan(entry)
    assert hit is not None
    assert {match.field for match in hit.matches} >= {"name", "description"}
    assert LiteralSearch(replace(request, author="github.com/ALICE")).scan(entry)[0] is None


def test_evidence_limits_and_long_unicode_lines() -> None:
    """Bound excerpts without losing the match, even after case-fold expansions."""
    text = "ß" * 3000 + "needle" + "x" * 3000
    entry, revision = source(File("references/reference.txt", (text + "\nneedle" * 8).encode()))
    hit, _ = LiteralSearch(SearchRequest(query=SearchQuery("needle"), target="content")).scan(entry, revision)
    assert hit is not None
    assert hit.matches_truncated
    assert [match.start_line for match in hit.matches] == [1, 2, 3]
    for match in hit.matches:
        assert isinstance(match, ContentMatch)
        assert "needle" in match.text
        assert len(match.text) <= MAX_EXCERPT_CHARS
        assert match.start_line == match.end_line


def test_keyword_evidence_clips_around_the_first_matching_alternative() -> None:
    """A late Unicode match survives clipping when earlier query terms are absent."""
    text = "ß" * 3000 + "Straße" + "x" * 3000
    entry, revision = source(File("references/reference.txt", text.encode()))
    request = SearchRequest(query=SearchQuery("absent STRASSE"), target="content")
    hit, _ = LiteralSearch(request).scan(entry, revision)
    assert hit is not None
    assert "Straße" in hit.matches[0].text
    assert len(hit.matches[0].text) <= MAX_EXCERPT_CHARS
    validate_search_result(request, SearchResult(hits=(hit,)))


def test_skipped_files_keep_revision_identity() -> None:
    """Report nontext, invalid UTF-8 and oversized payloads independently of matching."""

    def patch(manifest: dict) -> None:
        manifest["assets"]["references/binary.bin"]["media_type"] = "application/octet-stream"

    entry, revision = source(
        File("references/binary.bin", b"needle"),
        File("references/invalid.txt", b"\xff"),
        File("references/large.txt", b"x" * 1_048_577),
        manifest_patch=patch,
    )
    hit, skipped = LiteralSearch(SearchRequest(query=SearchQuery("needle"), target="all")).scan(entry, revision)
    assert hit is None
    assert {s.reason for s in skipped} == {"unsupported_media_type", "invalid_utf8", "file_too_large"}
    assert all(s.uri.digest == revision.digest and s.uri.id == entry.uri.id for s in skipped)


def test_requires_matching_verified_revision() -> None:
    """Reject evidence built from a different revision or a missing payload."""
    entry, _ = source()
    _, different = source(File("references/other.txt", b"other"))
    search = LiteralSearch(SearchRequest(query=SearchQuery("retry"), target="all"))
    for revision in (None, different):
        with pytest.raises(InvalidDataError):
            search.scan(entry, revision)


@pytest.mark.parametrize(
    "patch",
    [
        {"path": "references/../secret"},
        {"lines": "0:1"},
        {"lines": "2:1"},
        {"lines": "1:2"},
        {"lines": "01:01"},
        {"lines": "1:1\n"},
        {"lines": "1:1:1"},
        {"lines": "-1:1"},
        {"lines": "a:b"},
        {"lines": 2},
        {"start-line": 2},
        {"target": "content"},
        {"text": "x" * 2049},
    ],
)
def test_evidence_wire_decoder_rejects_invalid_locations(patch: dict) -> None:
    """Require canonical ranges, bounded previews and safe source paths."""
    value = encode_result(sample())
    value["hits"][0]["matches"][0].update(patch)
    with pytest.raises(InvalidDataError):
        decode_result(value)


@pytest.mark.parametrize(
    ("lines", "text"),
    [("42:42", "Retry carefully."), ("42:44", "before\nRetry carefully.\nafter")],
)
def test_compact_ranges_preserve_source_lines(lines: str, text: str) -> None:
    """Accept inclusive single-line and multiline previews with matching line counts."""
    value = encode_result(sample())
    evidence = {"path": "CRAFT.md", "lines": lines, "text": text}
    value["hits"][0]["matches"] = [evidence]
    assert encode_result(decode_result(value))["hits"][0]["matches"] == [evidence]


def test_empty_result_requires_explicit_status() -> None:
    """An empty result retains required truncation, coverage and failure signals."""
    value = {"hits": [], "skipped": [], "errors": []}
    assert encode_result(decode_result(value)) == value
    with pytest.raises(ValidationError):
        RESULT.validate_python({"hits": []})


def test_former_names_are_not_metadata_evidence() -> None:
    """Reject former-name evidence from a remote search backend."""
    with pytest.raises(ValidationError):
        MetadataEvidence.model_validate({"field": "aliases", "text": "previous-name"})
