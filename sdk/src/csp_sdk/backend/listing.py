"""Bounded Craft listing over one store's catalog projection."""

import re
from dataclasses import dataclass
from itertools import pairwise
from typing import Self

from csp_sdk.backend.addressing import BackendAddressing
from csp_sdk.backend.contracts import validate_browser_url
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model._metadata import kind, timestamp
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.documents import load
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import DIGEST, NAME, CraftUri, StoreUri, exact_store, matches

DEFAULT_LIST_LIMIT = 1000
MAX_LIST_LIMIT = 10_000
MAX_CURSOR_CHARS = 512
CURSOR = rf"[A-Za-z0-9_-]{{1,{MAX_CURSOR_CHARS}}}"


def check_cursor(value: object) -> str:
    """Accept only the opaque lexical form a backend may issue."""
    if not isinstance(value, str) or re.fullmatch(CURSOR, value) is None:
        raise InvalidParameterError("invalid listing cursor", reason=ErrorReason.INVALID_CURSOR)
    return value


@dataclass(frozen=True)
class CraftListRequest:
    """One page of a store's Craft catalog in name order."""

    store: StoreUri
    cursor: str | None = None
    limit: int = DEFAULT_LIST_LIMIT

    def __post_init__(self) -> None:
        if not isinstance(self.store, StoreUri):
            raise InvalidParameterError("expected a StoreUri")
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_LIST_LIMIT:
            raise InvalidParameterError(
                f"list limit must be an integer from 1 to {MAX_LIST_LIMIT}", reason=ErrorReason.OUT_OF_RANGE
            )
        if self.cursor is not None:
            check_cursor(self.cursor)


@dataclass(frozen=True)
class CraftListEntry:
    """A Craft address and its lifecycle status in a catalog snapshot."""

    name: str
    uri: CraftUri
    default_revision_digest: str
    updated_at: str
    kinds: tuple[str, ...]
    deprecated: bool
    default_revision_revoked: bool
    browser_url: str | None = None

    def __post_init__(self) -> None:
        matches(self.name, NAME, "name")
        matches(self.default_revision_digest, DIGEST, "default_revision_digest")
        if not isinstance(self.uri, CraftUri) or self.uri.digest is not None:
            raise InvalidDataError("crafts/list", "entry must have an unpinned CraftUri")
        validate_browser_url(self.browser_url, self.uri.store)
        try:
            timestamp(self.updated_at)
        except ValueError as exc:
            raise InvalidDataError("crafts/list", "entry has an invalid updated_at") from exc
        if not isinstance(self.kinds, tuple) or not self.kinds:
            raise InvalidDataError("crafts/list", "entry must have a nonempty tuple of Craft kinds")
        for value in self.kinds:
            kind(value)
        if len(set(self.kinds)) != len(self.kinds) or ("intention" in self.kinds and self.kinds != ("intention",)):
            raise InvalidDataError("crafts/list", "entry has incompatible or duplicate Craft kinds")
        if not isinstance(self.deprecated, bool):
            raise InvalidDataError("crafts/list", "entry deprecated must be a boolean")
        if not isinstance(self.default_revision_revoked, bool):
            raise InvalidDataError("crafts/list", "entry default_revision_revoked must be a boolean")

    @property
    def order_key(self) -> tuple[str, str]:
        """Sort by display name and then by stable Craft ID."""
        return self.name, self.uri.id

    @classmethod
    def from_catalog(cls, entry: SearchEntry, *, browser_url: str | None = None) -> Self:
        """Select the listing fields from a validated catalog summary."""
        data = load(entry.raw, "catalog entry")
        return cls(
            name=entry.name,
            uri=entry.uri,
            default_revision_digest=entry.default_revision_digest,
            updated_at=data["updated_at"],
            kinds=tuple(data["kinds"]),
            deprecated=data.get("deprecated") is not None,
            default_revision_revoked=data["default_revision_revoked"],
            browser_url=browser_url,
        )

    def document(self) -> dict[str, object]:
        """Serialize a Craft listing row."""
        return {
            "uri": str(self.uri),
            "revision": {
                "digest": self.default_revision_digest,
                "metadata": {"name": self.name, "kinds": list(self.kinds)},
            },
            "updated_at": self.updated_at,
            "deprecated": self.deprecated,
            "default_revision_revoked": self.default_revision_revoked,
            **({"browser_url": self.browser_url} if self.browser_url is not None else {}),
        }


@dataclass(frozen=True)
class CraftListPage:
    """Craft entries in name order and the next cursor, if any."""

    crafts: tuple[CraftListEntry, ...]
    next_cursor: str | None = None


def validate_list_page(
    request: CraftListRequest, page: CraftListPage, *, addressing: BackendAddressing | None = None
) -> CraftListPage:
    """Reject a page outside the requested store, order or bound."""
    identity = addressing.store_identity if addressing is not None else exact_store
    if not isinstance(page, CraftListPage) or not isinstance(page.crafts, tuple):
        raise InvalidDataError("crafts/list", "backend must return a CraftListPage")
    if any(not isinstance(entry, CraftListEntry) for entry in page.crafts) or len(page.crafts) > request.limit:
        raise InvalidDataError("crafts/list", "page exceeds its limit or holds invalid entries")
    try:
        expected = identity(request.store)
        outside = any(identity(entry.uri.store) != expected for entry in page.crafts)
    except (CspError, ValueError) as exc:
        raise InvalidDataError("crafts/list", "entry store is invalid") from exc
    if outside:
        raise InvalidDataError("crafts/list", "entry is outside the requested store")
    if page.next_cursor is not None and (
        not isinstance(page.next_cursor, str) or re.fullmatch(CURSOR, page.next_cursor) is None
    ):
        raise InvalidDataError("crafts/list", "invalid next cursor")
    _check_order(page)
    return page


def _check_order(page: CraftListPage) -> None:
    if any(left.order_key >= right.order_key for left, right in pairwise(page.crafts)):
        raise InvalidDataError("crafts/list", "entries must be in ascending (name, ID) order")
    if len({entry.uri.id for entry in page.crafts}) != len(page.crafts):
        raise InvalidDataError("crafts/list", "entries must have unique IDs")
