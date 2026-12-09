"""Craft listing pages a store catalog by ID with request-bound opaque cursors."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import BackendStub, store_metadata

from csp_sdk.backend import (
    BackendOperations,
    CraftListEntry,
    CraftListPage,
    CraftListRequest,
    ResolveResult,
    UriPrefixAddressing,
    validate_list_page,
)
from csp_sdk.backend.listing import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model.catalog import SearchEntry, parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, new_craft_id
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.rpc.errors import INVALID_PARAMS
from csp_sdk.rpc.wire import ERROR_NAMES, decode_craft_list
from csp_sdk.toolbox.listing import CURSOR_LIFETIME_SECONDS, CatalogIndex, CatalogPager, list_page

STORE = StoreUri("csp+demo://example/store")
OTHER = StoreUri("csp+demo://example/other")
IDS = sorted(new_craft_id() for _ in range(5))
NAMES = ("alpha", "bravo", "charlie", "delta", "echo")
UPDATED_AT = "2026-09-21T13:07:00.000Z"


def summary(store: StoreUri, identity: str, name: str, *, deprecated: bool = False) -> SearchEntry:
    """Build one valid catalog summary."""
    return parse_summary(
        dump(
            {
                "id": identity,
                "uri": f"{store}#{identity}",
                "default_revision_name": name,
                "default_revision_digest": "sha256:" + "a" * 64,
                "updated_at": UPDATED_AT,
                "description": "An example Craft",
                "authors": ["github.com/alice"],
                "kinds": ["procedure"],
                "default_revision_revoked": name == "bravo",
                **(
                    {"deprecated": {"at": UPDATED_AT, "by": "github.com/alice", "reason": "Replaced"}}
                    if deprecated
                    else {}
                ),
            }
        )
    )


CATALOG = tuple(
    summary(STORE, identity, name, deprecated=name == "bravo")
    for identity, name in zip(reversed(IDS), reversed(NAMES), strict=True)
)


ENTRIES = tuple(CraftListEntry.from_catalog(entry) for entry in CATALOG)


def walk(request: CraftListRequest, entries: tuple[SearchEntry, ...] = CATALOG) -> list[str]:
    """Follow every next cursor from the first page."""
    walked, cursor = [], None
    while True:
        page = list_page(entries, replace(request, cursor=cursor))
        walked.extend(entry.uri.id for entry in page.crafts)
        if page.next_cursor is None:
            return walked
        cursor = page.next_cursor


@pytest.mark.parametrize("limit", [1, 2, 4, 5, 100])
def test_pages_cover_every_craft_once_in_name_order(limit: int) -> None:
    """Pages of any size join into the complete catalog sorted by name."""
    assert walk(CraftListRequest(STORE, limit=limit)) == IDS


def test_duplicate_names_are_ordered_by_id_across_pages() -> None:
    """Distinct Crafts with the same name retain a stable order through both cursor paths."""
    entries = tuple(summary(STORE, identity, "shared") for identity in reversed(IDS))
    assert walk(CraftListRequest(STORE, limit=1), entries) == IDS
    operation = Mock(side_effect=lambda request: list_page(entries, request))
    backend = BackendStub(
        BackendOperations(
            fetch=Mock(), resolve=Mock(return_value=ResolveResult(store_metadata(STORE))), list_crafts=operation
        ),
        UriPrefixAddressing("csp+demo://"),
    )
    lister = Client(backend, MemoryIndexState()).lister
    assert lister is not None
    assert [entry.uri.id for entry in lister.iterate(STORE, limit=1)] == IDS


def test_cursor_is_absent_only_when_nothing_follows() -> None:
    """A full final page carries no cursor, so no empty follow-up page is needed."""
    assert list_page(CATALOG, CraftListRequest(STORE, limit=5)).next_cursor is None
    assert list_page(CATALOG, CraftListRequest(STORE, limit=4)).next_cursor is not None


def test_cursor_is_bound_to_its_store() -> None:
    """A cursor issued for one store cannot continue a listing of another."""
    cursor = list_page(CATALOG, CraftListRequest(STORE, limit=1)).next_cursor
    with pytest.raises(InvalidParameterError) as caught:
        list_page(CATALOG, CraftListRequest(OTHER, cursor=cursor))
    assert caught.value.details.reason == ErrorReason.INVALID_CURSOR


@pytest.mark.parametrize("cursor", ["a", "bm90LWEtY3Vyc29y", "!", "a" * 513])
def test_malformed_cursor_is_rejected(cursor: str) -> None:
    """Forged or lexically invalid cursors fail with the cursor reason."""
    with pytest.raises(InvalidParameterError) as caught:
        list_page(CATALOG, CraftListRequest(STORE, cursor=cursor))
    assert caught.value.details.reason == ErrorReason.INVALID_CURSOR


@pytest.mark.parametrize(
    ("listed", "page"),
    [
        (CraftListRequest(STORE), CraftListPage((ENTRIES[0], ENTRIES[1]))),
        (CraftListRequest(STORE), CraftListPage((ENTRIES[4], ENTRIES[4]))),
        (CraftListRequest(STORE, limit=1), CraftListPage((ENTRIES[4], ENTRIES[3]))),
        (CraftListRequest(OTHER), CraftListPage((ENTRIES[4],))),
        (CraftListRequest(STORE), CraftListPage((ENTRIES[4],), "not a cursor")),
    ],
)
def test_invalid_pages_are_rejected(listed: CraftListRequest, page: CraftListPage) -> None:
    """Order, duplicates, bound, store, cursor syntax and store are checked."""
    with pytest.raises(InvalidDataError):
        validate_list_page(listed, page)


def dispatcher(operation: Mock) -> Dispatcher:
    """Serve a listing operation through the real dispatcher."""
    return Dispatcher(
        BackendStub(
            BackendOperations(fetch=Mock(), resolve=Mock(), list_crafts=operation),
            UriPrefixAddressing("csp+demo://"),
        )
    )


def call(served: Dispatcher, params: dict) -> dict:
    """Send one crafts/list request."""
    reply = dispatch_line(served, dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/list", "params": params}))
    assert isinstance(reply, dict)
    return reply


def test_rpc_returns_curation_fields_and_cursor() -> None:
    """The wire page identifies Crafts and carries a continuation for the remaining entries."""
    served = dispatcher(Mock(side_effect=lambda request: list_page(CATALOG, request)))
    result = call(served, {"store_uri": str(STORE), "limit": 2})["result"]
    assert set(result) == {"crafts", "next_cursor"}
    assert result["crafts"] == [
        {
            "uri": f"{STORE}#{identity}",
            "revision": {"digest": "sha256:" + "a" * 64, "metadata": {"name": name, "kinds": ["procedure"]}},
            "updated_at": UPDATED_AT,
            "deprecated": name == "bravo",
            "default_revision_revoked": name == "bravo",
        }
        for name, identity in zip(NAMES[:2], IDS[:2], strict=True)
    ]
    following = call(served, {"store_uri": str(STORE), "limit": 2, "cursor": result["next_cursor"]})["result"]
    assert [item["uri"] for item in following["crafts"]] == [f"{STORE}#{identity}" for identity in IDS[2:4]]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("uri",), f"{STORE}#{IDS[0]}@sha256:" + "a" * 64),
        (("index",), {"id": IDS[0], "updated_at": UPDATED_AT}),
        (("updated_at",), "2026-02-30T13:07:00.000Z"),
        (("revision", "metadata", "kinds"), []),
        (("revision", "metadata", "kinds"), ["procedure", "procedure"]),
        (("revision", "metadata", "kinds"), ["intention", "procedure"]),
        (("deprecated",), {"at": UPDATED_AT, "by": "github.com/alice", "reason": "Replaced"}),
        (("deprecated",), "false"),
        (("default_revision_revoked",), "false"),
        (("default_revision_revoked",), 0),
        (("default_revision_revoked",), None),
        (("revision", "digest"), "sha256:bad"),
        (("revision", "metadata"), {"kinds": ["procedure"]}),
    ],
)
def test_client_rejects_invalid_curation_fields(path: tuple[str, ...], value: object) -> None:
    """A backend cannot send unusable listing metadata to SDK consumers."""
    served = dispatcher(Mock(side_effect=lambda request: list_page(CATALOG, request)))
    entry = call(served, {"store_uri": str(STORE), "limit": 1})["result"]["crafts"][0]
    field = entry
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = value
    with pytest.raises(InvalidDataError):
        decode_craft_list({"crafts": [entry]})


def test_rpc_applies_default_and_maximum_page_sizes() -> None:
    """Omitting the limit uses the default and explicitly requesting the maximum is allowed."""
    operation = Mock(return_value=CraftListPage(()))
    served = dispatcher(operation)
    params = {"store_uri": str(STORE)}
    assert call(served, params)["result"] == {"crafts": []}
    assert operation.call_args.args[0].limit == DEFAULT_LIST_LIMIT
    assert call(served, {**params, "limit": MAX_LIST_LIMIT})["result"] == {"crafts": []}
    assert operation.call_args.args[0].limit == MAX_LIST_LIMIT
    error = call(served, {**params, "limit": MAX_LIST_LIMIT + 1})["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["data"] == {"reason": "out_of_range", "parameter": "/limit"}


@pytest.mark.parametrize("cursor", ["", "a b", "a" * 513, "bm90LWEtY3Vyc29y"])
def test_rpc_rejects_invalid_cursors(cursor: str) -> None:
    """Every cursor rejection uses the documented reason."""
    served = dispatcher(Mock(side_effect=lambda request: list_page(CATALOG, request)))
    error = call(served, {"store_uri": str(STORE), "cursor": cursor})["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["data"] == {"reason": "invalid_cursor", "parameter": "/cursor"}


def test_rpc_distinguishes_an_unavailable_snapshot_from_a_bad_cursor() -> None:
    """A usable cursor identifies its snapshot even in a fresh process."""
    original = dispatcher(Mock(side_effect=lambda request: list_page(CATALOG, request)))
    first = call(original, {"store_uri": str(STORE), "limit": 2})["result"]
    params = {"store_uri": str(STORE), "cursor": first["next_cursor"]}
    assert set(call(original, params)["result"]) == {"crafts"}

    updated = dispatcher(Mock(side_effect=lambda request: list_page(CATALOG[:-1], request)))
    error = call(updated, params)["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["data"] == {"reason": "cursor_expired", "parameter": "/cursor"}


def test_rpc_withholds_an_invalid_backend_page() -> None:
    """A page outside the requested store never reaches the caller."""
    other = replace(ENTRIES[-1], uri=CraftUri(OTHER, IDS[0]))
    error = call(dispatcher(Mock(return_value=CraftListPage((other,)))), {"store_uri": str(STORE)})["error"]
    assert ERROR_NAMES[error["code"]] == "InvalidStoredData"


def test_listing_is_advertised_only_when_supplied() -> None:
    """Discovery reflects the supplied operations."""
    absent = Dispatcher(
        BackendStub(BackendOperations(fetch=Mock(), resolve=Mock()), UriPrefixAddressing("csp+demo://"))
    )
    assert "crafts/list" not in {method["name"] for method in absent.discover()["methods"]}
    assert "crafts/list" in {method["name"] for method in dispatcher(Mock()).discover()["methods"]}


def test_client_iterates_pages() -> None:
    """The client follows every cursor at the verified canonical address."""
    alias = StoreUri("csp+demo://example/Store")
    operation = Mock(side_effect=lambda request: list_page(CATALOG, request))
    resolve = Mock(return_value=ResolveResult(store_metadata(STORE)))
    backend = BackendStub(
        BackendOperations(fetch=Mock(), resolve=resolve, list_crafts=operation), UriPrefixAddressing("csp+demo://")
    )
    lister = Client(backend, MemoryIndexState()).lister
    assert lister is not None
    assert [entry.uri.id for entry in lister.iterate(alias, limit=2)] == IDS
    assert operation.call_count == len(("page 1", "page 2", "page 3"))
    assert [request.args[0].store for request in operation.call_args_list] == [STORE] * 3
    assert [request.args for request in resolve.call_args_list] == [(alias,), (STORE,)]


def test_client_rejects_pages_that_go_backwards() -> None:
    """Pages of one catalog version must continue after the previous page's last name."""
    pages = iter((CraftListPage((ENTRIES[4], ENTRIES[3]), "next"), CraftListPage((ENTRIES[4],))))
    backend = BackendStub(
        BackendOperations(
            fetch=Mock(), resolve=lambda _: ResolveResult(store_metadata(STORE)), list_crafts=lambda _: next(pages)
        ),
        UriPrefixAddressing("csp+demo://"),
    )
    lister = Client(backend, MemoryIndexState()).lister
    assert lister is not None
    with pytest.raises(InvalidDataError):
        list(lister.iterate(STORE, limit=2))


class Clock:
    """A controllable wall clock."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        """Return the current fixture time."""
        return self.now


def test_names_sort_independently_of_ids() -> None:
    """Order follows the current name even when IDs sort differently."""
    swapped = tuple(summary(STORE, identity, name) for identity, name in zip(IDS, reversed(NAMES), strict=True))
    page = list_page(swapped, CraftListRequest(STORE))
    assert [entry.name for entry in page.crafts] == sorted(NAMES)
    assert [entry.uri.id for entry in page.crafts] == list(reversed(IDS))


def test_fresh_cursor_pins_the_traversal_catalog_without_reading_current_state() -> None:
    """Continuation pages reuse the retained catalog version and skip the current-state read."""
    clock, catalogs = Clock(), {"v1": CATALOG, "v2": (*CATALOG, summary(STORE, new_craft_id(), "bingo"))}
    pager, state = CatalogPager(clock=clock), {"version": "v1"}
    current = Mock(side_effect=lambda: pager.index(STORE, state["version"], lambda: catalogs[state["version"]]))
    first = pager.page(CraftListRequest(STORE, limit=2), current)
    state["version"] = "v2"
    clock.now += CURSOR_LIFETIME_SECONDS - 1
    second = pager.page(CraftListRequest(STORE, cursor=first.next_cursor, limit=2), current)
    assert current.call_count == 1
    assert [entry.name for entry in (*first.crafts, *second.crafts)] == ["alpha", "bravo", "charlie", "delta"]


def test_cursor_fails_if_only_a_newer_snapshot_is_available() -> None:
    """An expired retention window prevents continuing on a different catalog."""
    clock = Clock()
    added = summary(STORE, new_craft_id(), "bingo")
    catalogs, state = {"v1": CATALOG, "v2": (*CATALOG, added)}, {"version": "v1"}
    pager = CatalogPager(clock=clock)
    current = Mock(side_effect=lambda: pager.index(STORE, state["version"], lambda: catalogs[state["version"]]))
    first = pager.page(CraftListRequest(STORE, limit=2), current)
    state["version"] = "v2"
    clock.now += CURSOR_LIFETIME_SECONDS + 1
    with pytest.raises(InvalidParameterError) as caught:
        pager.page(CraftListRequest(STORE, cursor=first.next_cursor, limit=2), current)
    assert caught.value.reason == ErrorReason.CURSOR_EXPIRED
    assert current.call_count == len(("first page", "expired continuation"))


def test_fresh_requests_use_the_retained_index() -> None:
    """A retained catalog version answers new listings without rebuilding the index."""
    pager = CatalogPager()
    build = Mock(return_value=CATALOG)
    for _ in range(3):
        page = pager.page(CraftListRequest(STORE, limit=1), lambda: pager.index(STORE, "v1", build))
        assert [entry.uri.id for entry in page.crafts] == [IDS[0]]
    assert build.call_count == 1
    assert isinstance(pager.cached(STORE, "v1"), CatalogIndex)
