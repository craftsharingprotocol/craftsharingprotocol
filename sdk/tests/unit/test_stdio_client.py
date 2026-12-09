"""Verified stdio clients own named sessions and reject ambiguous scopes."""

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from helpers import assert_reaped, registration, store_metadata

from csp_sdk.backend import BackendOperations, StoreAudience, UriPrefixAddressing
from csp_sdk.client import Client, MemoryIndexState, StdioBackend, StdioRegistration, connect_stdio
from csp_sdk.errors import MissingRequiredMethodError, TransportError
from csp_sdk.model import StoreUri


def peer(directory: Path, scheme: str, mode: str = "normal") -> StdioRegistration:
    """Use independent subprocess peers with disjoint trusted address spaces."""
    directory.mkdir()
    return replace(registration(directory, mode), addressing=UriPrefixAddressing(f"csp+{scheme}://"))


@pytest.mark.parametrize("names", [("one",), ("one", "two")])
def test_all_sessions_close_on_normal_exit(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], names: tuple[str, ...]
) -> None:
    """Every discovered backend remains alive in scope and is reaped when it ends."""
    registrations = {name: peer(tmp_path / name, name) for name in names}
    with connect_stdio(registrations, MemoryIndexState()) as client:
        assert isinstance(client, Client)
        assert client.store_resolver is not None
        assert len(children) == len(names)
        assert all(process.poll() is None for process in children)
    for name in names:
        assert_reaped(tmp_path / name, children)


def test_later_discovery_failure_reaps_every_started_peer(
    tmp_path: Path, children: list[subprocess.Popen[bytes]]
) -> None:
    """A later peer missing required methods cannot leak its own or earlier processes."""
    one, two = tmp_path / "one", tmp_path / "two"
    registrations = {"one": peer(one, "one"), "two": peer(two, "two", "missing")}
    with pytest.raises(MissingRequiredMethodError), connect_stdio(registrations, MemoryIndexState()):
        pytest.fail("incompatible peer yielded backends")
    assert_reaped(one, children)
    assert_reaped(two, children)


def test_overlapping_scopes_fail_before_startup(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """Invalid trusted configuration is rejected before running any command."""
    registrations = {"one": peer(tmp_path / "one", "demo"), "two": peer(tmp_path / "two", "demo")}
    with pytest.raises(ValueError, match="overlapping"), connect_stdio(registrations, MemoryIndexState()):
        pytest.fail("overlapping scopes yielded backends")
    assert not children


@pytest.mark.parametrize("scoped", [False, True])
def test_timeouts_and_downloader_are_forwarded_by_name(monkeypatch: pytest.MonkeyPatch, *, scoped: bool) -> None:
    """Each backend gets its explicit deadline or the shared default and application downloader."""
    calls, closed = [], []
    downloader = Mock()

    @contextmanager
    def open_remote(registration: StdioRegistration, *, timeout: float, download: object) -> Iterator[StdioBackend]:
        name = registration.command[0]
        calls.append((name, timeout, download))
        try:
            yield SimpleNamespace(
                addressing=registration.addressing,
                operations=BackendOperations(fetch=Mock()),
                close=Mock(),
            )
        finally:
            closed.append(name)

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", open_remote)
    registrations = {
        name: StdioRegistration(addressing=UriPrefixAddressing(f"csp+{name}://"), command=(name,))
        for name in ("one", "two")
    }
    with connect_stdio(
        registrations,
        MemoryIndexState(),
        timeout=9,
        timeouts={"one": 4},
        download={"two": downloader} if scoped else downloader,
    ):
        assert closed == []
    assert calls == [("one", 4, None if scoped else downloader), ("two", 9, downloader)]
    assert closed == ["two", "one"]


@pytest.mark.parametrize("names", [(), ("",)])
def test_invalid_names_fail_before_startup(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], names: tuple[str, ...]
) -> None:
    """An empty group or name cannot start a backend process."""
    registrations = {name: peer(tmp_path / "one", "one") for name in names}
    with pytest.raises(ValueError, match="nonempty names"), connect_stdio(registrations, MemoryIndexState()):
        pytest.fail("invalid names yielded a client")
    assert not children


def test_application_failure_closes_every_session(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """A failure inside the client context reaps all its subprocesses."""
    registrations = {name: peer(tmp_path / name, name) for name in ("one", "two")}
    with pytest.raises(RuntimeError, match="application failed"), connect_stdio(registrations, MemoryIndexState()):
        raise RuntimeError("application failed")
    for name in registrations:
        assert_reaped(tmp_path / name, children)


@pytest.mark.parametrize("names", [("one",), ("one", "two")])
def test_invalid_write_retires_only_its_session(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> None:
    """The client wires acknowledgement failure to the session that performed the write."""
    closed = {name: Mock() for name in names}

    @contextmanager
    def open_remote(registration: StdioRegistration, **_options: object) -> Iterator[StdioBackend]:
        yield SimpleNamespace(
            addressing=registration.addressing,
            operations=BackendOperations(fetch=Mock(), create_store=Mock(return_value="invalid")),
            close=closed[registration.command[0]],
        )

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", open_remote)
    registrations = {
        name: StdioRegistration(addressing=UriPrefixAddressing(f"csp+{name}://"), command=(name,)) for name in names
    }
    store = StoreUri("csp+one://team/store")
    with connect_stdio(registrations, MemoryIndexState()) as client:
        with pytest.raises(TransportError):
            client.store_creator.create(store, store_metadata(store), StoreAudience(scope="personal"))
        closed["one"].assert_called_once_with()
        if "two" in closed:
            closed["two"].assert_not_called()
