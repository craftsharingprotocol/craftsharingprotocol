"""Page catalog snapshots by name and ID with cursors that pin each traversal."""

import base64
import binascii
import hashlib
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from csp_sdk.backend.listing import CraftListEntry, CraftListPage, CraftListRequest
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri, craft_id
from csp_sdk.toolbox.cache import ProjectionCache

CURSOR_LIFETIME_SECONDS = 300
_BINDING_CHARS = 16
_VERSION_CHARS = 32
_FIELDS = 4


def catalog_version(*parts: str) -> str:
    """Derive a bounded opaque catalog version from values that identify the catalog state."""
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:_VERSION_CHARS]


@dataclass(frozen=True)
class CatalogIndex:
    """One catalog version sorted by name and ID, with each Craft's position."""

    version: str
    entries: tuple[SearchEntry, ...]
    positions: Mapping[str, int]
    browser_url: Callable[[SearchEntry], str] | None = None

    @classmethod
    def build(
        cls, version: str, entries: Iterable[SearchEntry], *, browser_url: Callable[[SearchEntry], str] | None = None
    ) -> "CatalogIndex":
        """Sort summaries once so pages need no further scans."""
        ordered = tuple(sorted(entries, key=lambda entry: (entry.name, entry.uri.id)))
        positions = {entry.uri.id: index for index, entry in enumerate(ordered)}
        return cls(version, ordered, positions, browser_url)


@dataclass(frozen=True)
class _Position:
    version: str
    started: int
    last_id: str


def _binding(request: CraftListRequest) -> str:
    scope = f"crafts/list\0{request.store}".encode()
    return hashlib.sha256(scope).hexdigest()[:_BINDING_CHARS]


def _encode(request: CraftListRequest, position: _Position) -> str:
    fields = (_binding(request), position.version, str(position.started), position.last_id)
    return base64.urlsafe_b64encode(".".join(fields).encode()).decode().rstrip("=")


def _decode(request: CraftListRequest) -> _Position | None:
    if request.cursor is None:
        return None
    try:
        padded = request.cursor + "=" * (-len(request.cursor) % 4)
        fields = base64.urlsafe_b64decode(padded.encode()).decode().split(".")
        if len(fields) != _FIELDS or fields[0] != _binding(request) or not fields[1] or not fields[2].isdigit():
            raise ValueError("cursor belongs to another request")
        return _Position(fields[1], int(fields[2]), craft_id(fields[3]))
    except (binascii.Error, UnicodeError, ValueError, CspError) as exc:
        raise InvalidParameterError(
            "listing cursor is malformed or was issued for other parameters",
            reason=ErrorReason.INVALID_CURSOR,
            parameter="/cursor",
        ) from exc


class CatalogPager:
    """Serve pages from a memoized catalog index, pinning a traversal's version while its cursor is fresh."""

    def __init__(
        self,
        cache: ProjectionCache[CatalogIndex] | None = None,
        *,
        lifetime: int = CURSOR_LIFETIME_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._cache = cache if cache is not None else ProjectionCache()
        self._lifetime, self._clock = lifetime, clock

    @staticmethod
    def _key(store: StoreUri, version: str) -> str:
        return f"{store}\0{version}"

    def cached(self, store: StoreUri, version: str) -> CatalogIndex | None:
        """Return a retained index for this catalog version without reading the store."""
        return self._cache.peek(self._key(store, version))

    def index(
        self,
        store: StoreUri,
        version: str,
        entries: Callable[[], Iterable[SearchEntry]],
        *,
        browser_url: Callable[[SearchEntry], str] | None = None,
    ) -> CatalogIndex:
        """Build and retain the index for a catalog version, or return the one already retained."""

        def load() -> tuple[CatalogIndex, int]:
            built = CatalogIndex.build(version, entries(), browser_url=browser_url)
            return built, sum(len(entry.raw) * 3 for entry in built.entries) + 256

        return self._cache.memoize(self._key(store, version), load)

    def page(self, request: CraftListRequest, current: Callable[[], CatalogIndex]) -> CraftListPage:
        """Return one page. `current` reads current state and access and returns its catalog index."""
        position = _decode(request)
        now = int(self._clock())
        pinned = None
        start, started = 0, now
        if position is not None and 0 <= now - position.started <= self._lifetime:
            pinned = self.cached(request.store, position.version)
            started = position.started
        index = pinned if pinned is not None else current()
        if position is not None:
            if index.version != position.version:
                raise InvalidParameterError(
                    "listing snapshot is no longer available. Start again without a cursor",
                    reason=ErrorReason.CURSOR_EXPIRED,
                    parameter="/cursor",
                )
            previous = index.positions.get(position.last_id)
            if previous is None or previous + 1 == len(index.entries):
                raise InvalidParameterError(
                    "invalid listing position", reason=ErrorReason.INVALID_CURSOR, parameter="/cursor"
                )
            start = previous + 1
        crafts = tuple(
            CraftListEntry.from_catalog(entry, browser_url=index.browser_url(entry) if index.browser_url else None)
            for entry in index.entries[start : start + request.limit]
        )
        if start + request.limit >= len(index.entries):
            return CraftListPage(crafts)
        following = _Position(index.version, started, crafts[-1].uri.id)
        return CraftListPage(crafts, _encode(request, following))


def list_page(
    entries: Iterable[SearchEntry], request: CraftListRequest, *, version: str | None = None
) -> CraftListPage:
    """Page catalog entries without retaining an index, for small or in-memory catalogs."""
    materialized = tuple(entries)
    selected = version or catalog_version(*sorted(entry.raw.decode() for entry in materialized))
    return CatalogPager(ProjectionCache(max_entries=1)).page(
        request, lambda: CatalogIndex.build(selected, materialized)
    )
