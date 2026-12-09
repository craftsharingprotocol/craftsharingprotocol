"""Listing continuations reuse a credential's freshness check for 60 seconds; new traversals and other reads check."""

import time
from pathlib import Path

import pytest
from csp_sdk.backend import CraftListRequest, SearchRequest
from csp_sdk.errors import ErrorReason, InvalidParameterError
from csp_sdk.model.identity import CraftUri
from helpers import ID, OTHER_ID, STORE, URI, make_backend, revision_files

from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import READ_FRESHNESS_SECONDS

CREDENTIAL = "a" * 64


class Clock:
    """A controllable wall clock patched into the repository."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1_000_000.0
        monkeypatch.setattr(time, "time", lambda: self.now)


def _graphql(api: object) -> int:
    return sum(path == "graphql" for path, _, _ in api.calls)  # type: ignore[attr-defined]


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[object, object, Clock]:
    """Publish two Crafts through a backend whose credential can be identified."""
    clock = Clock(monkeypatch)
    api, roles = make_backend(tmp_path)
    api.credential_key = lambda: CREDENTIAL
    roles.operations.publish(URI, revision_files())
    roles.operations.publish(CraftUri(STORE, OTHER_ID), revision_files("alpha-helper", OTHER_ID))
    return api, roles, clock


def _restart(api: object, tmp_path: Path) -> object:
    """Start a new backend process over the same on-disk cache, as each CLI command does."""
    return BackendFactory().github(hosts=("github.com",), apis={"github.com": api}, cache_dir=tmp_path)


def test_a_new_traversal_always_checks(setup: tuple) -> None:
    """A request without a cursor reads current state even right after another listing."""
    api, roles, _ = setup
    roles.operations.list_crafts(CraftListRequest(STORE))
    api.calls.clear()
    roles.operations.list_crafts(CraftListRequest(STORE))
    assert _graphql(api) == 1


def test_a_continuation_in_a_new_process_reuses_the_check(setup: tuple, tmp_path: Path) -> None:
    """A cursor request within 60 seconds reuses the on-disk check and catalog."""
    api, roles, clock = setup
    first = roles.operations.list_crafts(CraftListRequest(STORE, limit=1))
    restarted = _restart(api, tmp_path)
    api.calls.clear()
    clock.now += READ_FRESHNESS_SECONDS - 1
    rest = restarted.operations.list_crafts(CraftListRequest(STORE, cursor=first.next_cursor, limit=1))
    assert [entry.uri.id for entry in rest.crafts] == [ID]
    assert _graphql(api) == 0


def test_the_window_expires(setup: tuple, tmp_path: Path) -> None:
    """After 60 seconds, a continuation checks current state again."""
    api, roles, clock = setup
    first = roles.operations.list_crafts(CraftListRequest(STORE, limit=1))
    restarted = _restart(api, tmp_path)
    api.calls.clear()
    clock.now += READ_FRESHNESS_SECONDS + 1
    restarted.operations.list_crafts(CraftListRequest(STORE, cursor=first.next_cursor, limit=1))
    assert _graphql(api) == 1


def test_an_own_write_discards_the_window(setup: tuple, tmp_path: Path) -> None:
    """A committed write makes the next continuation read current state."""
    api, roles, _ = setup
    first = roles.operations.list_crafts(CraftListRequest(STORE, limit=1))
    index = roles.operations.fetch(URI).index
    roles.operations.update(URI, revision_files("zulu-helper", prior=revision_files()), index.digest)
    restarted = _restart(api, tmp_path)
    api.calls.clear()
    with pytest.raises(InvalidParameterError) as caught:
        restarted.operations.list_crafts(CraftListRequest(STORE, cursor=first.next_cursor, limit=1))
    assert caught.value.reason == ErrorReason.CURSOR_EXPIRED
    assert _graphql(api) >= 1


@pytest.mark.parametrize("read", ["fetch", "search"])
def test_other_reads_always_check_current_state(setup: tuple, read: str) -> None:
    """The window never applies to Fetch or Search."""
    api, roles, _ = setup
    roles.operations.list_crafts(CraftListRequest(STORE))
    api.calls.clear()
    if read == "fetch":
        roles.operations.fetch(URI)
    else:
        roles.operations.search(SearchRequest(stores=(STORE,)))
    assert _graphql(api) >= 1


def test_an_unidentified_caller_checks_every_time(setup: tuple, tmp_path: Path) -> None:
    """Without a credential key, a continuation in a new process checks current state."""
    api, roles, _ = setup
    api.credential_key = lambda: None
    first = roles.operations.list_crafts(CraftListRequest(STORE, limit=1))
    restarted = _restart(api, tmp_path)
    api.calls.clear()
    restarted.operations.list_crafts(CraftListRequest(STORE, cursor=first.next_cursor, limit=1))
    assert _graphql(api) == 1
