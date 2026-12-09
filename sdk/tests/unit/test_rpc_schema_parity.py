"""Advertised parameter and result constraints agree with the established RPC boundary."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from helpers import RPC_URI, BackendStub, RpcResolution, RpcRetrieval
from jsonschema import Draft202012Validator
from unit.test_server import contract_cases

from csp_sdk.backend import BackendOperations, SearchResult, UriPrefixAddressing
from csp_sdk.errors import NotFoundError
from csp_sdk.model.documents import dump
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line

FETCHED = RpcRetrieval().fetch(RPC_URI)
PINNED = f"{RPC_URI}@{FETCHED.index.default_revision_digest}"
INVALID_PARAMS = -32602


@pytest.fixture
def backend() -> tuple[Dispatcher, dict[str, Mock]]:
    """Supply independently observed read handlers behind the real dispatcher."""
    handlers = {
        "auth/whoami": Mock(return_value="example.org/alice"),
        "crafts/assets/fetch": Mock(side_effect=NotFoundError("fixture file absent")),
        "crafts/search": Mock(return_value=SearchResult()),
        "stores/search": Mock(return_value=()),
    }
    return Dispatcher(
        BackendStub(
            operations=BackendOperations(
                fetch=RpcRetrieval().fetch,
                resolve=RpcResolution().resolve,
                fetch_file=handlers["crafts/assets/fetch"],
                whoami=handlers["auth/whoami"],
                search=handlers["crafts/search"],
                search_stores=handlers["stores/search"],
            ),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    ), handlers


def parameter_validator(dispatcher: Dispatcher, method: str, parameter: str) -> Draft202012Validator:
    """Resolve the actual discovery parameter without bypassing component references."""
    document = dispatcher.discover()
    operation = next(item for item in document["methods"] if item["name"] == method)
    schema = next(item["schema"] for item in operation["params"] if item["name"] == parameter)
    return Draft202012Validator({"components": document["components"], **schema})


def request(dispatcher: Dispatcher, method: str, parameter: str, value: object) -> dict:
    """Send one complete parameter object through JSON-RPC request validation."""
    params = {"craft_uri": PINNED} if method == "crafts/assets/fetch" else {}
    reply = dispatch_line(
        dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, parameter: value}})
    )
    assert isinstance(reply, dict)
    return reply


@pytest.mark.parametrize(
    ("method", "parameter", "value", "reason"),
    [
        ("auth/whoami", "store_uri_prefix", "csp+demo://example/", None),
        ("auth/whoami", "store_uri_prefix", "csp+demo://example/#craft", "invalid_store_uri"),
        ("auth/whoami", "store_uri_prefix", "csp+demo://example/%XX", "invalid_store_uri"),
        ("auth/whoami", "store_uri_prefix", "csp+https://code.", "invalid_store_uri"),
        ("crafts/assets/fetch", "path", "CRAFT.md", "invalid_value"),
        ("crafts/assets/fetch", "path", "craft_manifest.json", "invalid_value"),
        *[
            ("crafts/assets/fetch", "path", value, None if valid else "out_of_range" if not value else "invalid_path")
            for value, valid in (
                ("example.yml", True),
                ("content/a b.txt", True),
                ("content/é.txt", True),
                ("", False),
                ("/content/file", False),
                ("content//file", False),
                ("content/../file", False),
                ("content/./file", False),
                ("content\\file", False),
                ("content/file/", False),
                ("content/file\n", False),
                ("content/file\x00", False),
            )
        ],
        *[
            (
                "stores/search",
                "store_uri_prefix",
                value,
                None if valid else "out_of_range" if not value else "invalid_store_uri",
            )
            for value, valid in (
                ("csp+demo://", True),
                ("csp+demo://example/", True),
                ("csp+demo://example/library-", True),
                ("csp+demo://a/b%20c/", True),
                ("", False),
                ("csp+Demo://example/", True),
                ("csp+DEMO://example/", True),
                ("csp+demo://example/%GG", False),
                ("csp+demo://example/%", False),
                ("csp+demo://example//", False),
                ("csp+demo://example/?q=x", False),
                ("csp+demo://example/#fragment", False),
                ("csp+demo://example/\n", False),
            )
        ],
        *[
            ("crafts/search", "query", {"text": value}, None if valid else reason)
            for value, valid, reason in (
                ("bound", True, ""),
                ("a\nb", False, "invalid_query"),
                ("a\rb", False, "invalid_query"),
                ("a\x00b", False, "invalid_query"),
                ("a\n", False, "invalid_query"),
                ("", False, "out_of_range"),
                ("a" * 1024, True, ""),
                ("a" * 1025, False, "out_of_range"),
            )
        ],
        *[
            ("crafts/search", "filters", {"id": identity}, reason)
            for identity, reason in (
                (RPC_URI.id, None),
                (RPC_URI.id.upper(), "invalid_value"),
                ("craft_123", "invalid_value"),
                (123, "expected_string"),
                (None, "null_not_allowed"),
            )
        ],
    ],
)
def test_parameter_schema_matches_dispatch(
    backend: tuple[Dispatcher, dict[str, Mock]],
    method: str,
    parameter: str,
    value: object,
    reason: str | None,
) -> None:
    """Malformed lexical values retain controlled reasons and never reach a backend handler."""
    dispatcher, handlers = backend
    valid = reason is None
    assert parameter_validator(dispatcher, method, parameter).is_valid(value) is valid
    reply = request(dispatcher, method, parameter, value)
    if valid:
        assert reply.get("error", {}).get("code") != INVALID_PARAMS, reply
        handlers[method].assert_called_once()
    else:
        assert reply["error"]["code"] == INVALID_PARAMS, reply
        assert reply["error"]["data"]["reason"] == reason, reply
        handlers[method].assert_not_called()


@pytest.mark.parametrize(
    ("method", "parameter", "value", "reason"),
    [
        ("crafts/assets/fetch", "path", "content/e\u0301.txt", "invalid_path"),
        ("crafts/search", "query", {"text": "ß" * 513}, "query_casefold_too_long"),
    ],
)
def test_semantic_rejections_remain_runtime_checks(
    backend: tuple[Dispatcher, dict[str, Mock]], method: str, parameter: str, value: object, reason: str
) -> None:
    """NFC normalization and folded query length are semantic checks beyond the lexical schema."""
    dispatcher, handlers = backend
    assert parameter_validator(dispatcher, method, parameter).is_valid(value)
    reply = request(dispatcher, method, parameter, value)
    assert reply["error"]["code"] == INVALID_PARAMS
    assert reply["error"]["data"]["reason"] == reason
    handlers[method].assert_not_called()


def test_open_search_filters_remain_exact_strings(backend: tuple[Dispatcher, dict[str, Mock]]) -> None:
    """An unmatched future filter remains a valid exact-match query."""
    dispatcher, handlers = backend
    value = {"kind": "future-kind", "tag": "Exact Tag"}
    assert parameter_validator(dispatcher, "crafts/search", "filters").is_valid(value)
    assert "result" in request(dispatcher, "crafts/search", "filters", value)
    handlers["crafts/search"].assert_called_once()


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({}, "required"),
        ({"store_uri": str(RPC_URI.store)}, "unknown_parameter"),
        ({"store_uri": str(RPC_URI.store), "store_uri_prefix": "csp+demo://example/"}, "unknown_parameter"),
        ({"store_uri_prefix": None}, "null_not_allowed"),
    ],
)
def test_whoami_requires_the_prefix_parameter(
    backend: tuple[Dispatcher, dict[str, Mock]], params: dict, reason: str
) -> None:
    """Missing and null prefixes and unknown parameters fail before identity lookup."""
    dispatcher, handlers = backend
    reply = dispatch_line(dispatcher, dump({"jsonrpc": "2.0", "id": 1, "method": "auth/whoami", "params": params}))
    assert reply["error"]["code"] == INVALID_PARAMS
    assert reply["error"]["data"]["reason"] == reason
    handlers["auth/whoami"].assert_not_called()


@pytest.fixture(scope="module")
def exchanges() -> dict:
    """Obtain valid results from the public server contract exchanges."""
    return contract_cases()


@pytest.mark.parametrize(
    ("method", "path", "value", "valid"),
    [
        ("stores/search", ("hits",), [{"store": {"uri": "not-a-uri"}}], False),
        ("stores/search", ("hits",), [{"store_uri": str(RPC_URI.store)}], False),
        ("stores/search", ("hits",), [{"store": {"uri": str(RPC_URI.store)}}], True),
        (
            "stores/search",
            ("hits",),
            [{"store": {"uri": str(RPC_URI.store), "browser_url": "https://example.com/store"}}],
            True,
        ),
        (
            "stores/search",
            ("hits",),
            [{"store": {"uri": str(RPC_URI.store), "browser_url": "javascript:alert(1)"}}],
            False,
        ),
        ("stores/search", ("hits",), [{"store": {"uri": str(RPC_URI.store), "browser_url": None}}], False),
        (
            "stores/search",
            ("hits",),
            [{"store": {"uri": str(RPC_URI.store)}, "match": {"field": "description", "text": "Example"}}],
            True,
        ),
        (
            "stores/search",
            ("hits",),
            [{"store": {"uri": str(RPC_URI.store), "match": {"field": "description", "text": "Example"}}}],
            False,
        ),
        ("stores/resolve", ("store", "metadata", "uri"), "not-a-uri", False),
        ("crafts/assets/fetch", ("asset", "path"), "content/é.txt", False),
        ("crafts/assets/fetch", ("asset", "craft_uri"), PINNED, False),
        ("crafts/fetch", ("craft", "revision", "manifest", "assets"), {"content/../secret": {}}, False),
        ("crafts/fetch", ("craft", "revision", "content", "entrypoint"), "/content/SKILL.md", False),
        (
            "crafts/fetch",
            ("craft", "index", "revisions", FETCHED.index.default_revision_digest, "source"),
            str(RPC_URI),
            False,
        ),
        (
            "crafts/fetch",
            ("craft", "index", "revisions", FETCHED.index.default_revision_digest, "source"),
            PINNED,
            True,
        ),
        ("crafts/search", ("hits", 0, "craft", "uri"), PINNED, False),
        ("crafts/search", ("hits", 0, "craft", "uri"), str(RPC_URI), True),
        (
            "crafts/search",
            ("errors",),
            [{"error": {"code": 1009, "message": "unavailable"}, "store": "not-a-uri"}],
            False,
        ),
        (
            "crafts/search",
            ("errors",),
            [{"error": {"code": 1009, "message": "unavailable"}, "store": str(RPC_URI.store)}],
            True,
        ),
        *[
            (
                "crafts/search",
                ("skipped",),
                [{"reason": "invalid_utf8", "craft_uri": uri, "path": "content/file.txt"}],
                valid,
            )
            for uri, valid in ((str(RPC_URI), False), (PINNED, True))
        ],
    ],
)
def test_result_schema_uses_resource_specific_aliases(
    exchanges: dict, method: str, path: tuple[str | int, ...], value: object, *, valid: bool
) -> None:
    """Result URI pinning and canonical paths retain the resource's own constraints."""
    document = exchanges["document"]
    operation = next(item for item in document["methods"] if item["name"] == method)
    validator = Draft202012Validator({"components": document["components"], **operation["result"]["schema"]})
    original = next(item["result"] for item in exchanges["exchanges"] if item["method"] == method)
    assert validator.is_valid(original)
    modified = deepcopy(original)
    target = modified
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert validator.is_valid(modified) is valid
