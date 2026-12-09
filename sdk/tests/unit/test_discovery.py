"""Backend discovery decoding preserves schemas independently of consumer policy."""

from copy import deepcopy

import pytest

from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.rpc.discovery import MAX_JSON_INTEGER, DiscoveryLimits, decode_discovery


def document() -> dict:
    """Describe a partial backend with one required field and a schema reference."""
    return {
        "openrpc": "1.4.1",
        "info": {"title": "Partial backend", "version": "0.19.0", "x-contact": "local"},
        "x-backend": {"opaque": True},
        "methods": [
            {
                "name": "extensions/inspect",
                "params": [
                    {"name": "target", "required": True, "schema": {"$ref": "#/components/schemas/Target"}},
                    {"name": "verbose", "required": False, "schema": {"type": "boolean"}},
                ],
            }
        ],
        "components": {
            "schemas": {"Target": {"type": "string"}},
            "examples": {"target": {"value": "example"}},
        },
    }


def test_partial_discovery_preserves_descriptors_and_components() -> None:
    """Inspection can decode a backend without imposing verified-client required reads."""
    source = document()
    before = deepcopy(source)
    decoded = decode_discovery(source)
    assert decoded.methods == {"extensions/inspect": ("target",)}
    assert decoded.parameters["extensions/inspect"] == source["methods"][0]["params"]
    assert decoded.components == source["components"]
    assert decoded.schemas == source["components"]["schemas"]
    assert source == before


def test_empty_discovery_has_empty_components_and_parameters() -> None:
    """Optional parameter lists and components may be absent."""
    source = document()
    del source["components"]
    del source["methods"][0]["params"]
    decoded = decode_discovery(source)
    assert decoded.methods == {"extensions/inspect": ()}
    assert decoded.parameters == {"extensions/inspect": []}
    assert decoded.components == decoded.schemas == {}


@pytest.mark.parametrize(
    ("path", "invalid"),
    [
        ((), []),
        (("info",), []),
        (("methods",), {}),
        (("methods",), [False]),
        (("methods", 0, "name"), ""),
        (("methods",), document()["methods"] * 2),
        (("methods", 0, "params"), {}),
        (("methods", 0, "params"), [False]),
        (("methods", 0, "params", 0), {"required": True}),
        (("methods", 0, "params"), [{"name": "target", "required": True}] * 2),
        (("methods", 0, "params", 0, "required"), "true"),
        (("components",), None),
        (("components", "schemas"), []),
    ],
    ids=[
        "root",
        "info",
        "methods",
        "method",
        "empty-name",
        "duplicate-method",
        "params",
        "parameter",
        "required-name",
        "duplicate-required",
        "required-flag",
        "components",
        "schemas",
    ],
)
def test_invalid_discovery_is_rejected(path: tuple, invalid: object) -> None:
    """Malformed capabilities cannot become callable methods or editor schemas."""
    source = document()
    if not path:
        source = invalid
    else:
        target = source
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = invalid
    with pytest.raises(InvalidDataError):
        decode_discovery(source)


def test_discovery_requires_document_identity() -> None:
    """The advertised binding information includes the OpenRPC title."""
    source = document()
    del source["info"]["title"]
    with pytest.raises(InvalidDataError):
        decode_discovery(source)


@pytest.mark.parametrize("version", ["0.19.1", "0.20.0", "1.0.0"])
def test_discovery_rejects_an_incompatible_binding(version: str) -> None:
    """Both discovery consumers use the same supported binding version rule."""
    source = document()
    source["info"]["version"] = version
    with pytest.raises(OperationError) as error:
        decode_discovery(source)
    assert error.value.code == "UnsupportedRpcVersion"


LIMITS = {"max_message_bytes": 4096, "max_batch_items": 8}


def searchable(store_uris: dict) -> dict:
    """Describe a backend whose search advertises one store-list schema."""
    source = document()
    source["methods"].append({"name": "crafts/search", "params": [{"name": "store_uris", "schema": store_uris}]})
    source["components"]["schemas"]["StoreList"] = {"type": "array", "maxItems": 12}
    source["x-csp-limits"] = LIMITS
    return source


def test_discovery_decodes_advertised_limits() -> None:
    """Advertised request limits are typed and absent limits stay unknown."""
    source = document()
    assert decode_discovery(source).limits is None
    source["x-csp-limits"] = LIMITS
    assert decode_discovery(source).limits == DiscoveryLimits(4096, 8, MAX_JSON_INTEGER)


@pytest.mark.parametrize(
    ("store_uris", "bound"),
    [
        ({"type": "array", "maxItems": 16}, 16),
        ({"anyOf": [{"type": "array", "maxItems": 16}]}, 16),
        ({"$ref": "#/components/schemas/StoreList"}, 12),
        ({"anyOf": [{"type": "array", "maxItems": 16}, {"type": "array"}]}, MAX_JSON_INTEGER),
        ({"type": "array"}, MAX_JSON_INTEGER),
    ],
    ids=["inline", "optional", "reference", "unbounded-branch", "unbounded"],
)
def test_uri_list_limit_comes_from_the_search_store_list(store_uris: dict, bound: int) -> None:
    """The URI-list bound is the largest list the advertised store_uris schema accepts."""
    assert decode_discovery(searchable(store_uris)).limits == DiscoveryLimits(4096, 8, bound)


@pytest.mark.parametrize("bound", [0, 1.5, True, 2**53])
def test_invalid_store_list_bound_is_rejected(bound: object) -> None:
    """A store-list maxItems must be a positive safe integer."""
    with pytest.raises(InvalidDataError):
        decode_discovery(searchable({"type": "array", "maxItems": bound}))


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        {key: value for key, value in LIMITS.items() if key != "max_batch_items"},
        {**LIMITS, "max_depth": 8},
        {**LIMITS, "max_uri_list_items": 16},
        {**LIMITS, "max_batch_items": 0},
        {**LIMITS, "max_batch_items": True},
        {**LIMITS, "max_batch_items": 8.0},
        {**LIMITS, "max_message_bytes": 2**53},
    ],
    ids=["array", "missing", "extra", "uri-list-member", "zero", "boolean", "float", "unsafe-integer"],
)
def test_invalid_advertised_limits_are_rejected(invalid: object) -> None:
    """Limits must match the DiscoveryLimits schema before a client sizes requests from them."""
    source = document()
    source["x-csp-limits"] = invalid
    with pytest.raises(InvalidDataError):
        decode_discovery(source)


def test_effective_limits_take_the_smaller_value_per_field() -> None:
    """A backend can lower but never raise the local limits."""
    local = DiscoveryLimits(1024, 64, 1000)
    assert local.within(DiscoveryLimits(4096, 8, 1000)) == DiscoveryLimits(1024, 8, 1000)
    assert local.within(None) is local
