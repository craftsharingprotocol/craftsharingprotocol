"""CSP wire method identifiers and trusted method classifications."""

from enum import StrEnum

from csp_sdk.errors._codes import READ_METHODS, REPLAYABLE_METHODS

__all__ = ["READ_METHODS", "REPLAYABLE_METHODS", "Method"]


class Method(StrEnum):
    """Names in the CSP OpenRPC contract, independent of backend support."""

    DISCOVER = "rpc.discover"
    WHOAMI = "auth/whoami"
    CRAFT_SEARCH = "crafts/search"
    CRAFT_LIST = "crafts/list"
    CRAFT_FETCH = "crafts/fetch"
    CRAFT_ASSET_FETCH = "crafts/assets/fetch"
    CRAFT_PUBLISH = "crafts/publish"
    CRAFT_UPDATE = "crafts/update"
    CRAFT_DEPRECATE = "crafts/deprecate"
    CRAFT_UNDEPRECATE = "crafts/undeprecate"
    REVISION_REVOKE = "crafts/revisions/revoke"
    REVISION_UNREVOKE = "crafts/revisions/unrevoke"
    CRAFT_DELETE = "crafts/delete"
    REVISION_DELETE = "crafts/revisions/delete"
    STORE_RESOLVE = "stores/resolve"
    STORE_CREATE = "stores/create"
    STORE_UPDATE = "stores/update"
    STORE_SEARCH = "stores/search"
