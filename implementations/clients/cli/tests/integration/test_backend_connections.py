"""Client routing, registration validation and session ownership at the CLI boundary."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from csp_sdk.backend import (
    BackendOperations,
    ResolveResult,
    SearchRequest,
    SearchResult,
    StoreAudience,
    UriPrefixAddressing,
)
from csp_sdk.client import MemoryIndexState
from csp_sdk.errors import InvalidParameterError, OperationError, UnauthenticatedError, UnsupportedSchemeError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri
from csp_sdk.model.store import store_metadata_digest

from csp.formats.servers import StdioServerDef
from csp.formats.store import StoreRegistration
from csp.ops.backend_connection import connect_backends
from csp.ops.federated_search import federated_search
from csp.workspace import CspConfig, Workspace
from csp.workspace.backend_connection import connect_backends as connect_workspace


def metadata(store: StoreUri, name: str = "store") -> bytes:
    return json.dumps(
        {
            "csp_spec": "0.19.0",
            "uri": str(store),
            "name": name,
            "description": "Testing",
            "guidelines": "Reviewed content",
            "tags": [],
            "curator": {"uri": "github.com/alice"},
        }
    ).encode()


@pytest.fixture
def sessions(monkeypatch):
    entered, exited, timeouts = [], [], {}
    remotes = {}

    @contextmanager
    def open_remote(registration, *, timeout, download=None):
        name = registration.command[0]
        entered.append(name)
        timeouts[name] = timeout
        remote = remotes[name]
        if isinstance(remote, Exception):
            raise remote
        try:
            yield remote
        finally:
            exited.append(name)

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", open_remote)

    def register(name, prefix, *, update_store=None, fetch_files=None, timeout=None):
        remote = SimpleNamespace(
            addressing=UriPrefixAddressing(prefix),
            operations=BackendOperations(
                fetch=Mock(side_effect=AssertionError("unexpected craft fetch")),
                fetch_file=Mock(side_effect=AssertionError("unexpected single-file fallback")),
                fetch_files=fetch_files,
                resolve=lambda store: ResolveResult(metadata(store, name), StoreAudience(scope="personal")),
                update_store=update_store,
            ),
            close=Mock(),
        )
        remotes[name] = remote
        return StdioServerDef(uri_prefixes=[prefix], command=[name], timeout=timeout), remote

    return register, remotes, entered, exited, timeouts


def test_routes_same_scheme_to_disjoint_named_connections(sessions):
    register, _, entered, exited, timeouts = sessions
    one, _ = register("one", "csp+https://one.example/", timeout=4)
    two, _ = register("two", "csp+https://two.example/")
    with connect_backends({"one": one, "two": two}, MemoryIndexState(), timeout=9) as client:
        for name in ("one", "two"):
            resolved = client.store_resolver.resolve(StoreUri(f"csp+https://{name}.example/team/store"))
            assert json.loads(resolved.store_metadata)["name"] == name
        assert exited == []
    assert entered == ["one", "two"]
    assert exited == ["two", "one"]
    assert timeouts == {"one": 4, "two": 9}


@pytest.mark.parametrize("signed_in", [True, False])
@pytest.mark.parametrize("active_default", [False, True])
def test_one_backend_uses_default_and_overridden_accounts_in_the_same_search(
    tmp_path, monkeypatch, signed_in, active_default
):
    work, personal, second = (StoreUri(f"csp+https://github.com/team/{name}") for name in ("work", "personal", "other"))
    alternate = StoreUri("csp+https://github.com/team/old-personal")
    work_user, personal_user = UserUri("github.com/alice-work"), UserUri("github.com/alice-personal")
    entry = StdioServerDef(
        uri_prefixes=["csp+https://github.com/"],
        command=["csp-backend-github", "serve", "--stdio"],
        user_uri=None if active_default else work_user,
    )
    workspace = Workspace(root=tmp_path)
    workspace.config_fs_provider().save(CspConfig(user_ids={"github.com": UserUri("github.com/old-pin")}))

    def local_login(*args, **kwargs):
        pytest.fail("store identity consulted local gh")

    monkeypatch.setattr("csp.providers.github.host.GitHubHostProvider.current_user", local_login)
    workspace.servers_fs_provider().add("github", entry)
    stores = workspace.vault.stores_fs_provider()
    stores.configure(StoreRegistration(personal, user_uri=personal_user))
    stores.configure(StoreRegistration(second, user_uri=personal_user))
    opened, searches, resolved = [], {}, []

    @contextmanager
    def open_remote(registration, **_kwargs):
        if "--user-uri" in registration.command:
            assert registration.command[-2] == "--user-uri"
            user = registration.command[-1]
        else:
            assert active_default
            user = work_user
        opened.append(user)

        def resolve(store):
            resolved.append((user, store))
            if user == personal_user and not signed_in:
                raise UnauthenticatedError("saved account unavailable")
            return ResolveResult(metadata(personal if store == alternate else store), StoreAudience(scope="personal"))

        def search(request):
            searches[user] = request.stores
            if user == personal_user and not signed_in:
                raise UnauthenticatedError("saved account unavailable")
            return SearchResult(())

        def whoami(prefix):
            if user == personal_user and not signed_in:
                raise UnauthenticatedError("saved account unavailable")
            return user

        yield SimpleNamespace(
            addressing=registration.addressing,
            operations=BackendOperations(fetch=Mock(), resolve=resolve, search=search, whoami=whoami),
            close=Mock(),
        )

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", open_remote)
    assert workspace.identity.write_account(work) == (None if active_default else work_user)
    assert workspace.identity.write_account(personal) == personal_user
    with connect_workspace(workspace) as client:
        assert opened == [work_user]
        assert client.whoami(work) == work_user
        request = SearchRequest(stores=(work, personal, second))
        if signed_in:
            assert client.whoami(personal) == personal_user
            client.search.search(request)
        else:
            with pytest.raises(UnauthenticatedError, match="saved account unavailable"):
                client.whoami(personal)
            with pytest.raises(UnauthenticatedError, match="saved account unavailable"):
                client.search.search(request)
        with pytest.raises(InvalidDataError, match="different credential context"):
            client.store_resolver.resolve(alternate)

    assert opened == [work_user, personal_user]
    assert searches == ({work_user: (work,), personal_user: (personal, second)} if signed_in else {})
    assert resolved == [
        (work_user, work),
        (personal_user, personal),
        *([(personal_user, second)] if signed_in else []),
        (work_user, alternate),
    ]

    opened.clear()
    with connect_workspace(workspace, store=personal) as client:
        assert opened == [personal_user]
        if signed_in:
            client.store_resolver.resolve(personal)
    assert opened == [personal_user]

    opened.clear()
    assert workspace.identity.resolve_for_store(work) == work_user
    assert opened == [work_user]

    if signed_in:
        opened.clear()
        report = federated_search(
            workspace.rpc_servers(), store_uris=(personal, second), store_users=workspace.identity.store_users()
        )
        assert report.errors == []
        assert opened == [personal_user]


def test_invalid_write_acknowledgement_retires_only_its_connection(sessions):
    register, _, _, exited, _ = sessions
    one, first = register("one", "csp+https://one.example/", update_store=lambda *_: "sha256:" + "0" * 64)
    two, second = register("two", "csp+https://two.example/")
    store = StoreUri("csp+https://one.example/team/store")
    before, after = metadata(store), metadata(store, "replacement")
    with connect_backends({"one": one, "two": two}, MemoryIndexState()) as client:
        with pytest.raises(OperationError) as failure:
            client.store_updater.update(store, after, store_metadata_digest(before))
        assert failure.value.code == "TransportError"
        assert failure.value.retryable
        first.close.assert_called_once_with()
        second.close.assert_not_called()
    assert exited == ["two", "one"]


@pytest.mark.parametrize("inside", [False, True])
def test_local_download_policy_is_scoped_to_the_selected_store(tmp_path, monkeypatch, sessions, inside):
    from csp_sdk.client import stdio

    register, _, _, _, _ = sessions
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    entry, _ = register("local", "csp+file://")
    entry = entry.model_copy(update={"download_roots": [str(trusted)]})
    store = StoreUri.from_path((trusted if inside else tmp_path).resolve() / "draft")
    open_remote = stdio.open_stdio
    downloaders = []

    def record(registration, *, timeout, download=None):
        downloaders.append(download)
        return open_remote(registration, timeout=timeout, download=download)

    monkeypatch.setattr(stdio, "open_stdio", record)
    with connect_backends({"local": entry}, MemoryIndexState(), stores=(store,)):
        pass
    (downloader,) = downloaders
    assert (downloader is not None) is inside


def test_startup_failure_closes_sessions_already_opened(sessions):
    register, remotes, _, exited, _ = sessions
    one, _ = register("one", "csp+https://one.example/")
    two, _ = register("two", "csp+https://two.example/")
    remotes["two"] = RuntimeError("startup failed")
    with pytest.raises(RuntimeError, match="startup failed"):
        with connect_backends({"one": one, "two": two}, MemoryIndexState()):
            pytest.fail("failed startup yielded a client")
    assert exited == ["one"]


@pytest.mark.parametrize("count", [1, 2])
def test_connections_preserve_batched_file_retrieval(sessions, count):
    register, _, _, exited, _ = sessions
    batch = Mock(return_value=())
    entry, _ = register("one", "csp+https://one.example/", fetch_files=batch)
    servers = {"one": entry}
    if count == 2:
        servers["two"], _ = register("two", "csp+https://two.example/")
    uri = CraftUri(StoreUri("csp+https://one.example/team/store"), "craft_4z3gq4mysx9j79mr9dby5grfgq")
    with connect_backends(servers, MemoryIndexState()) as client:
        assert list(client.fetch_files(uri, Mock(), ())) == []
        batch.assert_called_once()
    assert exited == (["two", "one"] if count == 2 else ["one"])


@pytest.mark.parametrize("prefix", ["csp+https://", "csp+https://one.example/team/"])
def test_overlapping_scopes_fail_before_backend_startup(sessions, prefix):
    register, _, entered, _, _ = sessions
    one, _ = register("one", "csp+https://one.example/")
    two, _ = register("two", prefix)
    with pytest.raises(InvalidParameterError, match="overlapping scopes"):
        with connect_backends({"one": one, "two": two}, MemoryIndexState()):
            pytest.fail("overlapping registrations yielded a client")
    assert entered == []


def test_differently_cased_scopes_route_independently(sessions):
    register, _, entered, _, _ = sessions
    one, _ = register("one", "csp+https://one.example/Team/")
    two, _ = register("two", "csp+https://one.example/team/")
    with connect_backends({"one": one, "two": two}, MemoryIndexState()) as client:
        resolved = client.store_resolver.resolve(StoreUri("csp+https://one.example/Team/store"))
        assert json.loads(resolved.store_metadata)["name"] == "one"
        resolved = client.store_resolver.resolve(StoreUri("csp+https://one.example/team/store"))
        assert json.loads(resolved.store_metadata)["name"] == "two"
    assert entered == ["one", "two"]


def test_unregistered_store_fails_before_backend_startup(sessions):
    register, _, entered, _, _ = sessions
    one, _ = register("one", "csp+https://one.example/")
    with pytest.raises(UnsupportedSchemeError, match="no matching trusted registration"):
        with connect_backends({"one": one}, MemoryIndexState(), stores=(StoreUri("csp+https://other.example/store"),)):
            pytest.fail("an unregistered store yielded a client")
    assert entered == []


@pytest.mark.parametrize(
    ("servers", "store", "command"),
    [
        (False, "csp+https://github.com/alice/crafts", "csp servers add github --host github.com"),
        (True, "csp+https://other.example/alice/crafts", "csp servers add github --host other.example"),
        (False, "csp+file:///srv/crafts", "csp servers add file --root <directory>"),
    ],
)
def test_unserved_store_names_the_command_that_registers_a_backend(sessions, servers, store, command):
    register, _, _, _, _ = sessions
    registered = {"one": register("one", "csp+https://one.example/")[0]} if servers else {}
    with pytest.raises(UnsupportedSchemeError) as raised:
        with connect_backends(registered, MemoryIndexState(), stores=(StoreUri(store),)):
            pytest.fail("an unserved store yielded a client")
    assert any(command in note for note in raised.value.__notes__)


@pytest.mark.parametrize(
    ("preset", "prefix", "store", "scope", "argument"),
    [
        (
            "github",
            "csp+https://github.com/",
            "csp+https://code.example.com/team/crafts",
            "csp+https://code.example.com/",
            "--host code.example.com",
        ),
        ("file", "csp+file:///srv/other/", "csp+file:///srv/crafts", "csp+file:///srv/crafts/", "--root"),
    ],
)
def test_unserved_store_with_an_existing_preset_asks_for_a_review_instead(
    sessions, tmp_path, preset, prefix, store, scope, argument
):
    from csp.workspace.providers.servers_fs import ServersFileSystemProvider

    register, _, _, _, _ = sessions
    existing, _ = register(preset, prefix)
    with pytest.raises(UnsupportedSchemeError) as raised:
        with connect_backends({preset: existing}, MemoryIndexState(), stores=(StoreUri(store),)):
            pytest.fail("an unserved store yielded a client")
    notes = " ".join(raised.value.__notes__)
    assert f"The {preset!r} registration does not cover this store" in notes
    assert scope in notes and argument in notes
    assert "csp servers add" in notes and "will not replace it" in notes

    provider = ServersFileSystemProvider(tmp_path / "servers.yml")
    assert provider.add(preset, existing) is True
    with pytest.raises(ValueError, match="already differs"):
        provider.add(preset, existing.model_copy(update={"uri_prefixes": [prefix, scope]}))

    reviewed, _ = register(preset, scope)
    with connect_backends({preset: reviewed}, MemoryIndexState(), stores=(StoreUri(store),)) as client:
        assert client is not None


def test_unserved_store_of_another_scheme_has_no_registration_hint(sessions):
    register, _, _, _, _ = sessions
    one, _ = register("one", "csp+https://one.example/")
    with pytest.raises(UnsupportedSchemeError) as raised:
        with connect_backends({"one": one}, MemoryIndexState(), stores=(StoreUri("csp+ssh://host/alice/crafts"),)):
            pytest.fail("an unserved store yielded a client")
    assert not getattr(raised.value, "__notes__", [])
