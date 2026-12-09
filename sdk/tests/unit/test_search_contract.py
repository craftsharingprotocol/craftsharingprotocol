"""Search boundary checks for direct consumers and JSON-RPC evidence."""

from dataclasses import replace

import pytest
from helpers import STORE
from helpers import search_result as sample
from test_literal_search import source

from csp_sdk.backend.search import (
    ContentMatch,
    ResultLimit,
    SearchFailure,
    SearchQuery,
    SearchRequest,
    SearchResult,
    SkippedContent,
)
from csp_sdk.client.client import SearchClient
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.search_codec import decode_result, encode_result
from csp_sdk.rpc.wire import encode_search
from csp_sdk.toolbox.literal_search import LiteralSearch


def test_minimal_wire_defaults_and_evidence_round_trip() -> None:
    """The smallest wire query preserves verified revision identity and source lines."""
    request = SearchRequest(query=SearchQuery("retry-after"), target="all")
    assert encode_search(request) == {"query": {"text": "retry-after"}, "target": "all"}
    result = sample()
    value = encode_result(result)
    revision = value["hits"][0]["craft"]["revision"]
    assert revision["digest"] == result.hits[0].craft.default_revision_digest
    assert revision["metadata"]["name"] == result.hits[0].craft.name
    assert "current" not in value["hits"][0]["craft"]
    assert "aliases" not in value["hits"][0]["craft"]
    assert "revoked" not in value["hits"][0]["craft"]
    assert value["hits"][0]["craft"]["deprecated"] is False
    assert value["hits"][0]["matches"] == [{"path": "references/reference.txt", "lines": "2:2", "text": "Retry-After"}]
    assert decode_result(value) == result
    assert SearchClient(lambda _: result).search(request) == result


@pytest.mark.parametrize(
    "optional", [{}, {"tags": ["network"], "exclusion_contexts": [], "applicability_contexts": ["Timeout"]}]
)
def test_search_round_trip_preserves_optional_metadata(optional: dict) -> None:
    """Keep optional metadata values and distinguish empty lists from omitted fields."""
    value = encode_result(sample())
    metadata = value["hits"][0]["craft"]["revision"]["metadata"]
    for field in ("tags", "applicability_contexts", "exclusion_contexts"):
        metadata.pop(field, None)
    metadata.update(optional)
    assert encode_result(decode_result(value)) == value


@pytest.mark.parametrize("field", ["current", "default-revision", "default_revision_digest"])
@pytest.mark.parametrize("retain_default", [False, True])
def test_search_revision_selection_requires_the_wire_field(field: str, *, retain_default: bool) -> None:
    """Reject competing or substituted revision selectors in Search responses."""
    value = encode_result(sample())
    craft = value["hits"][0]["craft"]
    craft[field] = craft["revision"]["digest"]
    if not retain_default:
        del craft["revision"]
    with pytest.raises(InvalidDataError):
        decode_result(value)


@pytest.mark.parametrize("revoked", [False, True])
@pytest.mark.parametrize("deprecated", [False, True])
def test_search_filters_revoked_defaults(*, revoked: bool, deprecated: bool) -> None:
    """Use the catalog snapshot before emitting a search projection."""
    entry, _ = source()
    data = load(entry.raw, "catalog entry")
    data["default_revision_revoked"] = revoked
    if deprecated:
        data["deprecated"] = {"at": data["updated_at"], "by": "github.com/alice", "reason": "Superseded"}
    entry = parse_summary(dump(data))
    request = SearchRequest(query=SearchQuery("bound"), target="metadata")
    hit, _ = LiteralSearch(request).scan(entry)
    if revoked:
        assert hit is None
    else:
        assert hit is not None
        summary = load(hit.craft.raw, "search summary")
        assert summary == {
            **{key: value for key, value in data.items() if key != "default_revision_revoked"},
            "deprecated": deprecated,
        }
        result = SearchResult((hit,))
        value = encode_result(result)
        assert value["hits"][0]["craft"]["deprecated"] is deprecated
        assert decode_result(value) == result
        assert SearchClient(lambda _: SearchResult((hit,))).search(request).hits == (hit,)


@pytest.mark.parametrize(
    ("field", "value"), [("aliases", []), ("revoked", {}), ("index", {}), ("default_revision_revoked", False)]
)
def test_wire_search_summary_rejects_catalog_history(field: str, value: object) -> None:
    """The search contract cannot silently accept catalog history fields."""
    result = encode_result(sample())
    result["hits"][0]["craft"][field] = value
    with pytest.raises(InvalidDataError):
        decode_result(result)


@pytest.mark.parametrize(
    "fault",
    [
        "id",
        "pinned-uri",
        "multiline-description",
        "intention-kinds",
        "unknown-metadata",
        "deprecated-string",
        "deprecated-missing",
    ],
)
def test_search_summary_preserves_identity_and_metadata_validation(fault: str) -> None:
    """Reduced search summaries retain the catalog's shared integrity checks."""
    result = encode_result(sample())
    craft = result["hits"][0]["craft"]
    if fault == "id":
        craft["id"] = "craft_00000000008008000000000000"
    elif fault == "pinned-uri":
        craft["uri"] += "@" + craft["revision"]["digest"]
    elif fault == "multiline-description":
        craft["revision"]["metadata"]["description"] += "\nsecond line"
    elif fault == "intention-kinds":
        craft["revision"]["metadata"]["kinds"] = ["intention", "procedure"]
    elif fault == "unknown-metadata":
        craft["revision"]["metadata"]["unknown"] = "unrecognized metadata"
    elif fault == "deprecated-string":
        craft["deprecated"] = "false"
    else:
        del craft["deprecated"]
    with pytest.raises(InvalidDataError):
        decode_result(result)


@pytest.mark.parametrize(
    ("field", "text"),
    [("description", "Bound retries"), ("applicability_contexts", "Transient failures")],
)
def test_flat_metadata_evidence_round_trip(field: str, text: str) -> None:
    """Match scalar and list metadata without a target tag or array index."""
    entry, _ = source()
    request = SearchRequest(query=SearchQuery(text), target="metadata")
    hit, _ = LiteralSearch(request).scan(entry)
    assert hit is not None
    result = SearchResult((hit,))
    value = encode_result(result)
    assert value["hits"][0]["matches"] == [{"field": field, "text": text}]
    assert decode_result(value) == result
    assert SearchClient(lambda _: result).search(request) == result


def test_multiline_content_preview_round_trip() -> None:
    """Preserve an inclusive preview range through wire encoding and consumer checks."""
    original = sample()
    preview = ContentMatch("references/reference.txt", 1, 3, "before\nRetry-After\nafter")
    result = replace(original, hits=(replace(original.hits[0], matches=(preview,)),))
    value = encode_result(result)
    assert value["hits"][0]["matches"] == [{"path": preview.path, "lines": "1:3", "text": preview.text}]
    assert decode_result(value) == result
    assert (
        SearchClient(lambda _: result).search(SearchRequest(query=SearchQuery("retry-after"), target="all")) == result
    )


@pytest.mark.parametrize(
    "fault",
    ["line", "path", "oversize", "coverage", "truncated", "evidence-truncated", "pin", "snake-case", "skipped-files"],
)
def test_untrusted_wire_result_is_rejected(fault: str) -> None:
    """Reject false locations, unsafe paths, ambiguous wire names and concealed omissions."""
    value = encode_result(sample())
    match = value["hits"][0]["matches"][0]
    if fault == "line":
        match["lines"] = "4:2"
    elif fault == "path":
        match["path"] = "references/../secret"
    elif fault == "oversize":
        match["text"] = "x" * 2049
    elif fault == "coverage":
        value["coverage"] = {"complete": True, "skipped": []}
    elif fault == "truncated":
        value["truncated"] = False
    elif fault == "evidence-truncated":
        value["hits"][0]["matches_truncated"] = True
    elif fault == "pin":
        value["skipped"] = [
            {"craft_uri": value["hits"][0]["craft"]["uri"], "path": "references/x", "reason": "invalid_utf8"}
        ]
    elif fault == "skipped-files":
        value["skipped-files"] = []
    else:
        match["start_line"] = 2
    with pytest.raises(InvalidDataError):
        decode_result(value)


def test_result_limit_detail_round_trip() -> None:
    """Preserve result_limit details independently of file omissions and failures."""
    original = sample()
    craft = original.hits[0].craft
    file = SkippedContent(
        CraftUri(craft.uri.store, craft.uri.id, craft.default_revision_digest), "references/debug.log", "file_too_large"
    )
    failure = SearchFailure("Unavailable", StoreUri("csp+https://github.com/other/store"))
    result = replace(original, skipped=(ResultLimit(), file), errors=(failure,))
    value = encode_result(result)
    assert value["skipped"] == [
        {"reason": "result_limit"},
        {"craft_uri": str(file.uri), "path": "references/debug.log", "reason": "file_too_large"},
    ]
    assert value["errors"] == [
        {"error": {"code": 1009, "message": "unavailable"}, "store": "csp+https://github.com/other/store"}
    ]
    assert decode_result(value) == result
    request = SearchRequest(query=SearchQuery("retry-after"), limit=1, target="all")
    assert SearchClient(lambda _: result).search(request) == result


def test_file_omissions_do_not_imply_result_limit() -> None:
    """Multiple skipped files are valid when the result selection is below its limit."""
    original = sample()
    craft = original.hits[0].craft
    pinned = CraftUri(craft.uri.store, craft.uri.id, craft.default_revision_digest)
    skipped = (
        SkippedContent(pinned, "references/debug.log", "file_too_large"),
        SkippedContent(pinned, "references/invalid.txt", "invalid_utf8"),
    )
    result = replace(original, skipped=skipped)
    request = SearchRequest(query=SearchQuery("retry-after"), target="all")
    assert SearchClient(lambda _: result).search(request) == result


@pytest.mark.parametrize(
    "detail",
    [
        {"reason": "unknown"},
        {"reason": "result_limit", "path": "references/x"},
        {"reason": "file_too_large"},
        {"reason": "invalid_utf8", "craft_uri": str(STORE)},
    ],
)
def test_skipped_details_require_their_own_shape(detail: dict) -> None:
    """File omissions carry source locations and global limits carry only their reason."""
    value = encode_result(sample())
    value["skipped"] = [detail]
    with pytest.raises(InvalidDataError):
        decode_result(value)


def test_result_limit_detail_cannot_repeat() -> None:
    """One combined result has at most one result_limit omission."""
    value = encode_result(sample())
    value["skipped"] = [{"reason": "result_limit"}, {"reason": "result_limit"}]
    with pytest.raises(InvalidDataError):
        decode_result(value)


@pytest.mark.parametrize("fault", ["literal", "target", "browse", "skipped-scope", "metadata-skip", "truncated"])
def test_direct_consumers_check_request_evidence(fault: str) -> None:
    """Search results must satisfy request-specific scope and literal checks."""
    result = sample()
    request = SearchRequest(query=SearchQuery("retry-after"), stores=(STORE,), target="all")
    if fault == "literal":
        hit = result.hits[0]
        result = replace(
            result,
            hits=(replace(hit, matches=(ContentMatch("references/reference.txt", 1, 1, "unrelated"),)),),
        )
    elif fault == "target":
        request = replace(request, target="metadata")
    elif fault == "browse":
        request = replace(request, query=None)
    elif fault in ("skipped-scope", "metadata-skip"):
        store = StoreUri("csp+https://github.com/other/store") if fault == "skipped-scope" else STORE
        craft = result.hits[0].craft
        skipped = SkippedContent(
            CraftUri(store, craft.uri.id, craft.default_revision_digest), "references/invalid.txt", "invalid_utf8"
        )
        result = replace(result, hits=(), skipped=(skipped,))
        if fault == "metadata-skip":
            request = replace(request, target="metadata")
    else:
        result = replace(result, hits=(), skipped=(ResultLimit(),))
    with pytest.raises(InvalidDataError):
        SearchClient(lambda _: result).search(request)


def test_folded_query_fits_evidence_bound() -> None:
    """Expanded Unicode literals still fit completely inside a bounded excerpt."""
    entry, revision = source(File("references/reference.txt", ("x" * 3000 + "ffi" * 341).encode()))
    query = SearchQuery("ﬃ" * 341)
    hit, _ = LiteralSearch(SearchRequest(query=query, target="all")).scan(entry, revision)
    assert hit is not None
    assert query.text.casefold() in hit.matches[0].text.casefold()
