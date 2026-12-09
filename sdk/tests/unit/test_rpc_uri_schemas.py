"""Check advertised URI constraints against real request dispatch."""

from unittest.mock import Mock

from helpers import ID, RPC_URI, BackendStub, RpcRetrieval
from jsonschema import Draft202012Validator
from pydantic import TypeAdapter

from csp_sdk.backend import BackendOperations, UriPrefixAddressing
from csp_sdk.errors import NotFoundError
from csp_sdk.model._metadata import CraftId
from csp_sdk.model._metadata import CraftUriText as ModelCraftUriText
from csp_sdk.model.documents import dump
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.wire import encode_publication

DIGEST = "sha256:" + "a" * 64
INVALID_PARAMS = -32602
STORE_VALUES = [
    ("csp+demo://example/store", True),
    ("csp+demo://a/b%20c/%2f", True),
    ("csp+demo://a._~!$&'()*+,;=:@-/b", True),
    ("", False),
    ("invalid-uri", False),
    ("csp+Demo://example/store", True),
    ("1csp+demo://example/store", False),
    ("csp+demo://example", False),
    ("csp+demo://example/store?query=x", False),
    ("csp+demo://example/store#fragment", False),
    ("csp+demo://example/store%", False),
    ("csp+demo://example/store%xx", False),
    *[("csp+demo://example/store" + tail, False) for tail in ("\n", "\r", "\u2028", " ", "\x00")],
]
CRAFT_VALUES = (
    [(f"{store}#{ID}", valid) for store, valid in STORE_VALUES]
    + [
        (f"csp+demo://example/store#{identity}", valid)
        for identity, valid in [
            ("craft_00000000008008000000000000", True),
            ("craft_7zzzzzzzzz9zzvzzzzzzzzzzzz", True),
            (ID.upper(), False),
            (ID.replace("craft_", "other_"), False),
            (ID.removeprefix("craft_"), False),
            ("craft_00000000000000000000000000", False),
            ("craft_00000000008000000000000000", False),
            ("craft_8" + ID[7:], False),
            (ID[:-1], False),
            (ID + "0", False),
            (ID[:-1] + "i", False),
        ]
    ]
    + [
        (str(RPC_URI) + tail, False)
        for tail in ("@", "@sha256:abc", "@sha256:" + "A" * 64, "@" + DIGEST + "0", "\n", "\r", "\u2028")
    ]
)


def uri_contract_cases() -> dict:
    """Export independent boundary vectors and their runtime acceptance for JavaScript checks."""
    handler = Mock(side_effect=NotFoundError("test backend"))
    operations = BackendOperations(
        fetch=handler,
        fetch_file=handler,
        resolve=handler,
        publish=handler,
        update=handler,
        deprecate=handler,
        revoke=handler,
        search=handler,
    )
    dispatcher = Dispatcher(BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+demo://")))
    fetched = RpcRetrieval().fetch(RPC_URI)
    publication = {
        **encode_publication(fetched.files),
        "expected_index_digest": fetched.index.digest,
    }
    parameters = [
        ("stores/resolve", "store_uri", {}, "store"),
        ("crafts/search", "store_uris", {}, "store-list"),
        ("crafts/fetch", "craft_uri", {}, "craft"),
        ("crafts/assets/fetch", "craft_uri", {"path": "references/example.yml"}, "pinned"),
        (
            "crafts/publish",
            "craft_uri",
            {**encode_publication(fetched.files)},
            "unpinned",
        ),
        ("crafts/update", "craft_uri", publication, "unpinned"),
        (
            "crafts/publish",
            "source_craft_uri",
            {"craft_uri": str(RPC_URI), **encode_publication(fetched.files)},
            "source",
        ),
        ("crafts/update", "source_craft_uri", {"craft_uri": str(RPC_URI), **publication}, "source"),
        (
            "crafts/undeprecate",
            "craft_uri",
            {"expected_index_digest": fetched.index.digest, "reason": "Review complete"},
            "unpinned",
        ),
        (
            "crafts/revisions/unrevoke",
            "craft_uri",
            {"expected_index_digest": fetched.index.digest, "reason": "Review complete"},
            "pinned",
        ),
    ]
    cases = []
    for method, parameter, other, form in parameters:
        values = STORE_VALUES if form.startswith("store") else CRAFT_VALUES
        if not form.startswith("store"):
            values = [*values, *[(value + "@" + DIGEST, valid) for value, valid in CRAFT_VALUES]]
        if form == "source":
            values = [(value.replace("://example/", "://remote/"), valid) for value, valid in values]
        for value, lexical_valid in values:
            valid = lexical_valid
            params = dict(other)
            reason = "invalid_store_uri" if form.startswith("store") else "invalid_craft_uri"
            if valid and form in {"pinned", "unpinned", "source"}:
                pinned = "@" in value.split("#", 1)[1]
                valid = pinned == (form != "unpinned")
                reason = {
                    "pinned": "craft_uri_revision_required",
                    "unpinned": "revision_not_allowed",
                    "source": "source_revision_required",
                }[form]
                if form == "source":
                    identity = value.split("#", 1)[1].split("@", 1)[0]
                    params["craft_uri"] = f"{RPC_URI.store}#{identity}"
            wire_value = [value] if form == "store-list" else value
            handler.reset_mock()
            reply = dispatch_line(
                dispatcher,
                dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, parameter: wire_value}}),
            )
            assert isinstance(reply, dict)
            rejected = reply.get("error", {}).get("code") == INVALID_PARAMS
            assert rejected is not valid, (method, wire_value, reply)
            if not valid:
                assert reply["error"]["data"]["reason"] == reason, (method, wire_value, reply)
                handler.assert_not_called()
            cases.append({"method": method, "parameter": parameter, "value": wire_value, "valid": valid})
    return {"document": dispatcher.discover(), "cases": cases}


def test_discovery_uri_schemas_match_dispatch() -> None:
    """Reject malformed addresses and pinning mistakes before invoking backend operations."""
    contract = uri_contract_cases()
    methods = {method["name"]: method for method in contract["document"]["methods"]}
    for case in contract["cases"]:
        parameter = next(param for param in methods[case["method"]]["params"] if param["name"] == case["parameter"])
        validator = Draft202012Validator({**parameter["schema"], "components": contract["document"]["components"]})
        assert validator.is_valid(case["value"]) is case["valid"], case


def test_model_address_schema_preserves_uri_constraints() -> None:
    """Model metadata advertises the same identity grammar as RPC discovery."""
    validator = Draft202012Validator(TypeAdapter(ModelCraftUriText).json_schema())
    values = [*CRAFT_VALUES, *[(value + "@" + DIGEST, valid) for value, valid in CRAFT_VALUES]]
    for value, valid in values:
        assert validator.is_valid(value) is valid, value
    assert Draft202012Validator(TypeAdapter(CraftId).json_schema()).is_valid(ID)
    assert not Draft202012Validator(TypeAdapter(CraftId).json_schema()).is_valid("craft_00000000000000000000000000")
