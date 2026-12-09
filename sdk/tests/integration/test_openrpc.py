"""Check a caller-selected specification against the SDK binding."""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from helpers import RPC_URI, BackendStub
from jsonschema import Draft202012Validator
from test_parameter_errors import INVALID_PARAMS, valid_params
from test_server import _call, contract_cases

from csp_sdk.backend import BackendOperations, SearchResult, UriPrefixAddressing
from csp_sdk.backend.addressing import scope_mismatch
from csp_sdk.rpc._requests import _ERROR_TYPES, _PARAMETER_REASONS
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.rpc.methods import REPLAYABLE_METHODS, Method


def _contract_root() -> Path:
    root = Path(os.environ["CSP_SPEC_ROOT"])
    return root / "spec" if (root / "spec").is_dir() else root


def test_unregistered_scheme_uses_the_standard_client_error() -> None:
    """Local routing exposes the portable client error without an RPC allocation."""
    source = json.loads((_contract_root() / "openrpc-src.json").read_text())
    error = scope_mismatch()
    assert error.code == "UnsupportedScheme"
    assert error.public_data() == source["x-csp-client-errors"][error.code]["details"]
    assert error.code not in source["components"]["errors"]


def test_whoami_prefix_matches_the_portable_schema() -> None:
    """The served prefix grammar comes from the portable StoreUriPrefix schema."""
    common = json.loads((_contract_root() / "schemas/common.schema.json").read_text())
    methods = contract_cases()["document"]["methods"]
    whoami = next(method for method in methods if method["name"] == Method.WHOAMI)
    assert whoami["params"][0]["schema"]["pattern"] == common["$defs"]["StoreUriPrefix"]["pattern"]


def test_openrpc_contract_invariants() -> None:
    """Match runtime method names, parameters, required flags, and errors to the CSP contract."""
    source = json.loads((_contract_root() / "openrpc-src.json").read_text())
    served = contract_cases()["document"]
    administration = Dispatcher(
        BackendStub(
            BackendOperations(fetch=Mock(), resolve=Mock(), create_store=Mock(), update_store=Mock()),
            UriPrefixAddressing("csp+demo://"),
        )
    ).discover()
    served["methods"].extend(
        method for method in administration["methods"] if method["name"] in {Method.STORE_CREATE, Method.STORE_UPDATE}
    )
    expected = {method["name"]: method for method in source["methods"]}
    assert set(Method) == set(expected)
    for method in served["methods"]:
        contract = expected[method["name"]]
        assert {p["name"]: p.get("required", False) for p in method["params"]} == {
            p["name"]: p.get("required", False) for p in contract["params"]
        }
        assert method["errors"] == [
            {
                k: v
                for k, v in source["components"]["errors"][error["$ref"].rsplit("/", 1)[1]].items()
                if not k.startswith("x-")
            }
            for error in contract.get("errors", [])
        ]
    for document in (source, served):
        methods = document["methods"]
        assert len({method["name"] for method in methods}) == len(methods)
        assert "rpc.discover" in {method["name"] for method in methods}
        for method in methods:
            assert method["paramStructure"] == "by-name"
            params = method["params"]
            assert len({param["name"] for param in params}) == len(params)
            required = [param.get("required", False) for param in params]
            assert required == sorted(required, reverse=True)


def test_sdk_replay_support_matches_openrpc() -> None:
    """Match SDK replay support to the write methods declared in OpenRPC."""
    source = json.loads((_contract_root() / "openrpc-src.json").read_text())
    writes = {method["name"] for method in source["methods"] if not method.get("x-csp-read-only")}
    assert writes == REPLAYABLE_METHODS


def test_parameter_reason_mappings_are_documented() -> None:
    """The selected portable contract includes every controlled runtime parameter mapping."""
    source = json.loads((_contract_root() / "openrpc-src.json").read_text())
    documented = {
        name for name, entry in source["x-csp-error-reasons"].items() if "InvalidParameter" in entry["errors"]
    }
    assert _PARAMETER_REASONS | set(_ERROR_TYPES.values()) | {"null_not_allowed", "invalid_value"} <= set(documented)


@pytest.mark.parametrize(
    ("method", "params", "reason"),
    [
        (Method.CRAFT_FETCH, {}, "required"),
        (Method.CRAFT_FETCH, {"craft_uri": None}, "null_not_allowed"),
        (Method.CRAFT_FETCH, {"craft_uri": 42}, "expected_string"),
        (Method.CRAFT_FETCH, {"craft_uri": "invalid"}, "invalid_craft_uri"),
        (
            Method.CRAFT_ASSET_FETCH,
            {"craft_uri": str(RPC_URI), "path": "references/example.yml"},
            "craft_uri_revision_required",
        ),
        (
            Method.CRAFT_UPDATE,
            {**valid_params(Method.CRAFT_UPDATE), "expected_index_digest": "sha256:abcd"},
            "invalid_digest",
        ),
        (Method.CRAFT_SEARCH, {"filters": {"author": "invalid"}}, "invalid_user_uri"),
        (Method.CRAFT_SEARCH, {"store_uris": [str(RPC_URI.store), str(RPC_URI.store)]}, "duplicate_store_uris"),
        (Method.CRAFT_SEARCH, {"limit": 0}, "out_of_range"),
        (Method.CRAFT_SEARCH, {"query": {"text": "first\nsecond"}}, "invalid_query"),
        (Method.STORE_SEARCH, {"store_uri_prefix": "csp+other://"}, "backend_scope_mismatch"),
    ],
)
def test_dispatched_parameter_reasons_are_documented(method: str, params: dict, reason: str) -> None:
    """Real dispatch failures retain documented controlled reasons before backend invocation."""
    source = json.loads((_contract_root() / "openrpc-src.json").read_text())
    documented = {
        name for name, entry in source["x-csp-error-reasons"].items() if "InvalidParameter" in entry["errors"]
    }
    roles = Mock()
    operations = BackendOperations(
        fetch=roles.fetch,
        fetch_file=roles.fetch_file,
        resolve=roles.resolve,
        update=roles.update,
        search=roles.search,
        search_stores=roles.search_stores,
    )
    dispatcher = Dispatcher(BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+demo://")))
    response = _call(dispatcher, method, params)
    assert response["error"]["code"] == INVALID_PARAMS
    assert response["error"]["message"] == "Invalid params"
    assert response["error"]["data"]["reason"] == reason
    assert response["error"]["data"]["reason"] in documented
    assert roles.mock_calls == []


@pytest.mark.parametrize("text", [" \t", "\u00a0\u2003", "\u0085"])
@pytest.mark.parametrize("match", [None, "keywords", "phrase"])
def test_search_whitespace_semantics_follow_structural_validation(text: str, match: str | None) -> None:
    """Runtime Unicode term splitting rejects empty keywords while preserving phrase whitespace."""
    source = json.loads((_contract_root() / "openrpc.json").read_text())
    query = {"text": text, **({"match": match} if match is not None else {})}
    schema = source["components"]["schemas"]["CraftSearchQuery"]
    assert Draft202012Validator(schema).is_valid(query)
    search = Mock(return_value=SearchResult())
    dispatcher = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=Mock(), resolve=Mock(), search=search),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    response = _call(dispatcher, Method.CRAFT_SEARCH, {"query": query})
    if match == "phrase":
        assert "result" in response
        request = search.call_args.args[0]
        assert request.query.text == text
        assert request.query.match == "phrase"
    else:
        assert response["error"]["code"] == INVALID_PARAMS
        assert response["error"]["data"]["reason"] == "invalid_query"
        search.assert_not_called()


def _result_schemas(name: str) -> tuple[Draft202012Validator, ...]:
    source = json.loads((_contract_root() / "openrpc.json").read_text())
    runtime = contract_cases()["document"]
    schemas = []
    for document in (source, runtime):
        schema = (
            next(method["result"]["schema"] for method in document["methods"] if method["name"] == name)
            if "/" in name
            else document["components"]["schemas"]["Content" if document is runtime else name]
        )
        schemas.append(Draft202012Validator({"components": document["components"], **schema}))
    return tuple(schemas)


@pytest.mark.parametrize(
    "method",
    [
        "crafts/publish",
        "crafts/update",
        "crafts/deprecate",
        "crafts/undeprecate",
        "crafts/revisions/revoke",
        "crafts/revisions/unrevoke",
    ],
)
def test_mutation_result_contains_committed_state(method: str) -> None:
    """A successful mutation returns its complete committed index and digest."""
    result = next(item["result"] for item in contract_cases()["exchanges"] if item["method"] == method)
    assert set(result) == {"craft"}
    assert set(result["craft"]) == {"index", "index_digest"}
    assert result["craft"]["index"]["csp_spec"] == "0.19.0"
    assert all(schema.is_valid(result) for schema in _result_schemas(method))


@pytest.mark.parametrize("value", [{"text": ""}, {"text": "---\nname: example\n---\nBody"}])
def test_inline_craft_text(value: dict) -> None:
    """The entrypoint is inline and file inventory comes from the manifest."""
    for schema in _result_schemas("CraftContent"):
        assert schema.is_valid(value)
        assert not schema.is_valid({**value, "files": []})
        assert not schema.is_valid({"files": []})


@pytest.mark.parametrize(
    ("representation", "valid"),
    [
        ({"text": ""}, True),
        ({"base64": ""}, True),
        ({"url": "https://example.com/a"}, True),
        ({"url": "file:///tmp/a"}, True),
        ({"url": "https://user@example.com/a"}, False),
        ({"url": "https://example.com/a#fragment"}, False),
        ({"text": "", "base64": ""}, False),
    ],
)
def test_asset_result_contract(representation: dict, *, valid: bool) -> None:
    """Static and runtime discovery require a sized, closed asset result."""
    asset = {"size": 0, **representation}
    for schema in _result_schemas("crafts/assets/fetch"):
        assert schema.is_valid({"asset": asset}) is valid
        assert not schema.is_valid(asset)
        assert not schema.is_valid({"asset": representation})
        assert not schema.is_valid({"asset": {**asset, "path": "references/a.bin"}})
        assert not schema.is_valid({"asset": {**asset, "craft_uri": str(RPC_URI)}})
