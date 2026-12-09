"""Exact topic tags across portable models, search operations, and RPC schemas."""

import json
from unittest.mock import Mock

import pytest
import yaml
from helpers import STORE, BackendStub, build_revision, response, store_metadata, valid_metadata
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter, ValidationError

from csp_sdk.backend import BackendOperations, SearchQuery, SearchRequest, SearchResult, UriPrefixAddressing
from csp_sdk.backend.validation import validate_search_result
from csp_sdk.errors import OperationError
from csp_sdk.model import Tag, Tags, encode_index, parse_metadata
from csp_sdk.model._metadata import Metadata, validate_tag
from csp_sdk.model.catalog import SearchEntry, parse_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import VerifiedRevision, catalog_entry, verify_revision
from csp_sdk.model.store import _Store, validate_store
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.search_codec import decode_result, encode_result
from csp_sdk.toolbox.literal_search import LiteralSearch

INVALID_PARAMS = -32602

TAG_CASES = (
    [
        (value, True)
        for value in (
            "C++",
            "c#",
            ".net",
            "API Design",
            "UpperCase",
            "東京",
            "é",
            "e\u0301",
            "👩\u200d💻",
            "API\u00a0Design",
            "\ufeffTag\ufeff",
            "a" * 50,
            "😀" * 50,
            "e\u0301" * 25,
        )
    ]
    + [
        ("", False),
        (" ", False),
        ("a" * 51, False),
        ("😀" * 51, False),
        ("e\u0301" * 25 + "x", False),
        ("a\u2028b", False),
        ("a\u2029b", False),
        ("a\ud800b", False),
        ("a\udfffb", False),
        (1, False),
        (None, False),
    ]
    + [
        (value, False)
        for space in (" ", "\u00a0", "\u1680", "\u2000", "\u200a", "\u202f", "\u205f", "\u3000")
        for value in (space + "tag", "tag" + space)
    ]
    + [("a" + chr(code) + "b", False) for code in (*range(32), *range(0x7F, 0xA0))]
)

TAGS_CASES = [
    ([], True),
    (["C++", "c#", ".net", "API Design"], True),
    (["API Design", "api design"], True),
    (["é", "e\u0301"], True),
    (["C++", "C++"], False),
    ([""], False),
    ([" surrounding"], False),
    (["a" * 51], False),
    ([1], False),
    (None, False),
]


def tag_contract_cases() -> list[dict]:
    """Export independent vectors for the shared static and advertised schema checks."""
    cases = []
    for annotation, values, reference in (
        (Tag, TAG_CASES, "schemas/tags.schema.json#/$defs/Tag"),
        (Tags, TAGS_CASES, "schemas/tags.schema.json"),
    ):
        schema = TypeAdapter(annotation).json_schema()
        cases.extend(
            {"schema": schema, "value": value, "valid": valid, "specRef": reference} for value, valid in values
        )
    return cases


@pytest.mark.parametrize(("value", "valid"), TAG_CASES)
def test_tag_scalar_contract(value: object, *, valid: bool) -> None:
    """Unicode length, whitespace, and control boundaries preserve exact accepted strings."""
    adapter = TypeAdapter(Tag)
    assert Draft202012Validator(adapter.json_schema()).is_valid(value) is valid
    if valid:
        assert adapter.validate_python(value, strict=True) == value
        assert validate_tag(value) == value
    else:
        with pytest.raises(ValidationError):
            adapter.validate_python(value, strict=True)
        with pytest.raises(InvalidDataError, match="tag"):
            validate_tag(value)


@pytest.mark.parametrize(("value", "valid"), TAGS_CASES)
def test_tag_collection_contract(value: object, *, valid: bool) -> None:
    """Collections use exact uniqueness and allow empty arrays."""
    adapter = TypeAdapter(Tags)
    assert Draft202012Validator(adapter.json_schema()).is_valid(value) is valid
    if valid:
        assert adapter.validate_python(value, strict=True) == value
    else:
        with pytest.raises(ValidationError):
            adapter.validate_python(value, strict=True)


@pytest.mark.parametrize(("value", "valid"), TAGS_CASES)
def test_metadata_and_store_share_tags(value: object, *, valid: bool) -> None:
    """Store and Craft schemas enforce the same policy before publication or discovery."""
    craft = {**valid_metadata(), "tags": value}
    store = load(store_metadata(), "csp_store.json")
    store["tags"] = value
    for schema, document in ((Metadata, craft), (_Store, store)):
        assert Draft202012Validator(schema.model_json_schema(by_alias=True)).is_valid(document) is valid
    if valid:
        assert list(parse_metadata(yaml.safe_dump(craft).encode()).tags) == value
        validate_store(dump(store), STORE)
    else:
        with pytest.raises(InvalidDataError):
            parse_metadata(yaml.safe_dump(craft).encode())
        with pytest.raises(InvalidDataError):
            validate_store(dump(store), STORE)


def tagged_source(tags: list[str]) -> tuple[SearchEntry, VerifiedRevision]:
    """Build tagged immutable bytes and their store projection through the public model boundaries."""
    files, selected = build_revision({**valid_metadata(), "tags": tags})
    revision = verify_revision(files, selected)
    document = response().index.document()
    document["revisions"] = {selected: document["revisions"][document["default_revision_digest"]]}
    document["default_revision_digest"] = selected
    index = encode_index(document, STORE)
    entry = parse_summary(dump(catalog_entry(str(STORE), index, revision)))
    return entry, revision


def test_tag_round_trip_preserves_case_punctuation_and_unicode() -> None:
    """Publication projection and RPC search encoding preserve order and exact tag values."""
    tags = ["C++", "c#", ".net", "API Design", "api design", "é", "e\u0301", "👩\u200d💻"]
    entry, revision = tagged_source(tags)
    assert list(revision.metadata.tags) == tags
    assert load(entry.raw, "catalog entry")["tags"] == tags
    request = SearchRequest(tag="API Design", query=SearchQuery("api design"), target="metadata")
    hit, skipped = LiteralSearch(request).scan(entry)
    assert hit is not None
    assert not skipped
    result = SearchResult((hit,))
    validate_search_result(request, result)
    wire = encode_result(result)
    assert wire["hits"][0]["craft"]["revision"]["metadata"]["tags"] == tags
    assert decode_result(wire) == result


@pytest.mark.parametrize(
    ("requested", "found"),
    [("C++", True), ("c++", False), ("API Design", True), ("api design", False), ("é", True), ("e\u0301", False)],
)
def test_tag_filters_remain_exact(requested: str, *, found: bool) -> None:
    """Case-insensitive literal queries do not change exact tag filter equality."""
    entry, _ = tagged_source(["C++", "API Design", "é"])
    request = SearchRequest(tag=requested)
    hit, _ = LiteralSearch(request).scan(entry)
    assert (hit is not None) is found
    if not found:
        unfiltered, _ = LiteralSearch(SearchRequest()).scan(entry)
        with pytest.raises(InvalidDataError, match="exact filters"):
            validate_search_result(request, SearchResult((unfiltered,)))


@pytest.mark.parametrize("value", ["", " leading", "trailing ", "a" * 51, "a\x85b", "a\u2028b", "a\ud800b", 1])
def test_in_process_tag_filter_errors_are_controlled(value: object) -> None:
    """Direct operations cannot bypass Tag validation or leak model exceptions."""
    with pytest.raises(OperationError) as error:
        SearchRequest(tag=value)
    assert error.value.code == "InvalidParameter"
    assert error.value.reason == "invalid_value"


@pytest.mark.parametrize(
    ("value", "valid"),
    [("C++", True), ("API Design", True), ("e\u0301", True), (" leading", False), ("a" * 51, False), ("a\x85b", False)],
)
def test_rpc_tag_filter_preserves_values_and_rejects_before_backend(value: str, *, valid: bool) -> None:
    """The RPC filter and in-process operation observe the same exact value."""
    handler = Mock(return_value=SearchResult())
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=Mock(), resolve=Mock(), search=handler),
            addressing=UriPrefixAddressing("csp+https://"),
        )
    )
    request = {"jsonrpc": "2.0", "id": 1, "method": "crafts/search", "params": {"filters": {"tag": value}}}
    result = dispatch_line(dispatcher, json.dumps(request).encode())
    assert isinstance(result, dict)
    if valid:
        assert "result" in result
        assert handler.call_args.args[0].tag == value
    else:
        assert result["error"]["code"] == INVALID_PARAMS
        handler.assert_not_called()
