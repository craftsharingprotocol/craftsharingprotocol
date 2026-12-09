"""Decode backend capabilities without imposing a consumer's operation policy."""

from dataclasses import dataclass

from csp_sdk.backend.contracts import MAX_URI_ITEMS
from csp_sdk.errors import UnsupportedRpcVersionError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import MAX_BATCH_ITEMS, MAX_MESSAGE_BYTES, array, object_value, string
from csp_sdk.version import CSP_SPEC_VERSION

MAX_JSON_INTEGER = 2**53 - 1
COMPONENT_SCHEMA = "#/components/schemas/"


@dataclass(frozen=True)
class DiscoveryLimits:
    """Request limits one side enforces: `x-csp-limits` bounds and the advertised URI-list `maxItems`."""

    max_message_bytes: int
    max_batch_items: int
    max_uri_list_items: int

    def within(self, advertised: "DiscoveryLimits | None") -> "DiscoveryLimits":
        """Return the smaller of each limit, keeping these values where nothing is advertised."""
        if advertised is None:
            return self
        return DiscoveryLimits(
            min(self.max_message_bytes, advertised.max_message_bytes),
            min(self.max_batch_items, advertised.max_batch_items),
            min(self.max_uri_list_items, advertised.max_uri_list_items),
        )


LOCAL_LIMITS = DiscoveryLimits(MAX_MESSAGE_BYTES, MAX_BATCH_ITEMS, MAX_URI_ITEMS)


@dataclass(frozen=True)
class Discovery:
    """Advertised required fields, original parameter descriptors, and shared components."""

    methods: dict[str, tuple[str, ...]]
    parameters: dict[str, list[dict]]
    components: dict
    limits: DiscoveryLimits | None = None

    @property
    def schemas(self) -> dict:
        """Return component schemas without changing their local references."""
        return self.components.get("schemas", {})


def _required(params: object) -> tuple[str, ...]:
    if not isinstance(params, list) or any(not isinstance(param, dict) for param in params):
        raise InvalidDataError("rpc.discover", "invalid discovery parameters")
    fields = []
    for param in params:
        if "required" in param and type(param["required"]) is not bool:
            raise InvalidDataError("rpc.discover", "parameter required flag must be a boolean")
        if param.get("required") is True:
            field = string(param.get("name"))
            if field in fields:
                raise InvalidDataError("rpc.discover", "duplicate required parameter name")
            fields.append(field)
    return tuple(fields)


def _limits(value: object, max_uri_list_items: int) -> DiscoveryLimits:
    names = ("max_message_bytes", "max_batch_items")
    try:
        limits = object_value(value, set(names))
    except InvalidDataError:
        raise InvalidDataError("rpc.discover", "x-csp-limits must contain exactly the advertised limits") from None
    values = []
    for name in names:
        number = limits[name]
        if type(number) is not int or not 1 <= number <= MAX_JSON_INTEGER:
            raise InvalidDataError("rpc.discover", f"x-csp-limits {name} must be a positive integer")
        values.append(number)
    message_bytes, batch_items = values
    return DiscoveryLimits(message_bytes, batch_items, max_uri_list_items)


def _max_items(schema: object, schemas: dict) -> int:
    """Return the largest list an advertised schema accepts, following local references and alternatives."""
    if not isinstance(schema, dict):
        return MAX_JSON_INTEGER
    reference = schema.get("$ref")
    if isinstance(reference, str) and reference.startswith(COMPONENT_SCHEMA):
        return _max_items(schemas.get(reference.removeprefix(COMPONENT_SCHEMA)), schemas)
    branches = schema.get("anyOf", schema.get("oneOf"))
    if isinstance(branches, list) and branches:
        return max(_max_items(branch, schemas) for branch in branches)
    bound = schema.get("maxItems", MAX_JSON_INTEGER)
    if type(bound) is not int or not 1 <= bound <= MAX_JSON_INTEGER:
        raise InvalidDataError("rpc.discover", "maxItems must be a positive integer")
    return bound


def _uri_list_items(parameters: dict[str, list[dict]], schemas: dict) -> int:
    """Read the URI-list bound a backend advertises as the search store list's maxItems."""
    stores = next(
        (param.get("schema") for param in parameters.get(Method.CRAFT_SEARCH, []) if param.get("name") == "store_uris"),
        None,
    )
    return _max_items(stores, schemas)


def _openrpc_object(value: object, required: set[str], optional: set[str]) -> dict:
    extensions = (
        {key for key in value if isinstance(key, str) and key.startswith("x-")} if isinstance(value, dict) else set()
    )
    return object_value(value, required, optional | extensions)


def decode_discovery(value: object) -> Discovery:
    """Validate a supported binding document while retaining advertised request shapes."""
    document = _openrpc_object(value, {"openrpc", "info", "methods"}, {"servers", "components", "externalDocs"})
    string(document["openrpc"])
    info = _openrpc_object(
        document["info"], {"title", "version"}, {"description", "termsOfService", "contact", "license"}
    )
    string(info["title"])
    if string(info["version"]) != CSP_SPEC_VERSION:
        raise UnsupportedRpcVersionError(
            f"backend RPC binding {info['version']} is unsupported; this SDK implements {CSP_SPEC_VERSION}"
        )
    required: dict[str, tuple[str, ...]] = {}
    parameters: dict[str, list[dict]] = {}
    for method in array(document["methods"]):
        if not isinstance(method, dict):
            raise InvalidDataError("rpc.discover", "method must be an object")
        name = string(method.get("name"))
        if name in required:
            raise InvalidDataError("rpc.discover", "duplicate advertised method")
        params = method.get("params", [])
        required[name] = _required(params)
        parameters[name] = params
    components = document.get("components", {})
    if not isinstance(components, dict) or not isinstance(components.get("schemas", {}), dict):
        raise InvalidDataError("rpc.discover", "invalid discovery schemas")
    schemas = components.get("schemas", {})
    limits = (
        _limits(document["x-csp-limits"], _uri_list_items(parameters, schemas)) if "x-csp-limits" in document else None
    )
    return Discovery(required, parameters, components, limits)
