"""Tests for local user identity resolution (csp.workspace.identity)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from csp_sdk.errors import OperationError, PermissionDeniedError, UnauthenticatedError, UnavailableError, describe
from csp_sdk.model import UserUri
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from pydantic import ValidationError

from csp.clock import Clock, SystemClock
from csp.providers.protocols import HostProvider
from csp.store_uri import parse_store_input
from csp.workflow.config import set_telemetry_enabled, set_value
from csp.workspace import CspConfig, Workspace
from csp.workspace.cache import IdentityCache, IdentityCacheEntry
from csp.workspace.config import DraftStoreConfig
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
from tests.config_helpers import write_config
from tests.fakes import FakeProviders, FixedClock, register_destination


def _patch_whoami(monkeypatch: pytest.MonkeyPatch, login: str | None) -> None:
    """Patch the identity backend leaf (``HostProvider.current_user``) to return *login*."""
    monkeypatch.setattr(FakeProviders, "current_user", lambda self, *, host=None: login)


def _ws(
    root: Path,
    destination_uri: str | None = None,
    cached: IdentityCache | None = None,
    user_id_override: UserUri | None = None,
    clock: Clock | None = None,
    host_provider: HostProvider | None = None,
) -> Workspace:
    """Build a workspace with real identity storage and explicit account/time dependencies."""
    from csp.formats.servers import StdioServerDef
    from csp.formats.store import StoreRegistration

    ws = Workspace(
        root=root,
        user_id_override=user_id_override,
        clock=clock or SystemClock(),
        host_provider=host_provider or FakeProviders(username="alice"),
    )
    ws.servers_fs_provider().add(
        "github", StdioServerDef(uri_prefixes=["csp+https://"], command=["csp-backend-github", "serve", "--stdio"])
    )
    if destination_uri is not None:
        register_destination(ws.vault.stores_fs_provider(), StoreRegistration(parse_store_input(destination_uri)))
    if cached is not None:
        ws.identity_cache().save(cached)
    return ws


@pytest.fixture(autouse=True)
def _no_csp_user_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CSP_USER_URI", raising=False)


# -- CSP_USER_URI env var / --user-uri override -------------------------------


def test_env_var_enterprise_form(tmp_path: Path) -> None:
    u = _ws(tmp_path, user_id_override=UserUri("ghe.example.com/alice")).identity.resolve()
    assert u.host == "ghe.example.com"
    assert u.username == "alice"


def test_override_ignored_when_host_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # An override targeting github.com must not satisfy a request for an Enterprise host.
    _patch_whoami(monkeypatch, "alice-work")
    u = _ws(tmp_path, user_id_override=UserUri("github.com/alice")).identity.resolve(host="ghe.example.com")
    assert str(u) == "ghe.example.com/alice-work"


# -- host detection ---------------------------------------------------------


def test_identity_host_defaults_to_github(tmp_path: Path) -> None:
    assert _ws(tmp_path).identity.resolve().host == "github.com"
    assert _ws(tmp_path, "csp+https://github.com/alice/work").identity.resolve().host == "github.com"


def test_identity_host_prefers_enterprise_destination(tmp_path: Path) -> None:
    assert _ws(tmp_path, "csp+https://ghe.example.com/dev/repo").identity.resolve().host == "ghe.example.com"


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("csp+https://github.com/alice/crafts", "github.com/alice"),
        ("csp+https://ghe.example.com/dev/crafts", None),
        ("csp+file:///srv/crafts/team", "github.com/alice"),
    ],
)
def test_write_account_selects_each_destinations_configured_account(tmp_path, target, expected):
    from csp.formats.store import StoreRegistration

    workspace = _ws(tmp_path, user_id_override=UserUri("github.com/alice"))
    _file_server(workspace, "local", "/srv/crafts/")
    enterprise = parse_store_input("csp+https://ghe.example.com/dev/crafts")
    register_destination(workspace.vault.stores_fs_provider(), StoreRegistration(enterprise))
    assert workspace.identity.write_account(parse_store_input(target)) == expected


def test_explicit_identity_does_not_read_store_configuration(tmp_path: Path) -> None:
    from csp.workspace import Workspace

    ws = Workspace(root=tmp_path, user_id_override=UserUri("github.com/alice"))
    ws.vault.stores_yml.parent.mkdir(parents=True)
    ws.vault.stores_yml.write_text("stores: [broken\n")
    assert str(ws.identity.resolve()) == "github.com/alice"


# -- config.yml per-host map (multi-user) -----------------------------------


def test_config_map_resolves_per_host(tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.save(
        CspConfig(
            user_ids={
                "github.com": "github.com/alice",
                "ghe.example.com": "ghe.example.com/alice-work",
            }
        )
    )
    ws = _ws(tmp_path)
    assert str(ws.identity.resolve(host="github.com")) == "github.com/alice"
    assert str(ws.identity.resolve(host="ghe.example.com")) == "ghe.example.com/alice-work"


def test_config_map_round_trips_through_save(tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.save(CspConfig(user_ids={"ghe.example.com": "ghe.example.com/alice-work"}))
    assert provider.load().user_ids == {"ghe.example.com": "ghe.example.com/alice-work"}


def test_configured_identities_lists_every_host(tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.save(
        CspConfig(
            user_ids={
                "github.com": "github.com/alice",
                "ghe.example.com": "ghe.example.com/alice-work",
            }
        )
    )
    identities = _ws(tmp_path).identity.configured()
    assert {host: str(uri) for host, uri in identities.items()} == {
        "github.com": "github.com/alice",
        "ghe.example.com": "ghe.example.com/alice-work",
    }


def test_configured_identities_empty_when_unset(tmp_path: Path) -> None:
    assert _ws(tmp_path).identity.configured() == {}


# -- all_identities: config map merged with the auto-resolved default -------


def test_all_identities_merges_auto_resolved_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A host with no pinned entry still appears through normal resolution."""
    _patch_whoami(monkeypatch, "alice")
    identities = _ws(tmp_path).identity.all()
    assert {host: str(uri) for host, uri in identities.items()} == {"github.com": "github.com/alice"}


def test_all_identities_pinned_entry_wins_over_auto_resolved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.save(CspConfig(user_ids={"github.com": "github.com/pinned"}))
    _patch_whoami(monkeypatch, "someone-else")
    identities = _ws(tmp_path).identity.all()
    assert str(identities["github.com"]) == "github.com/pinned"


def test_all_identities_swallows_unresolvable_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
    provider.save(CspConfig(user_ids={"ghe.example.com": "ghe.example.com/alice-work"}))
    _patch_whoami(monkeypatch, None)
    identities = _ws(tmp_path).identity.all()
    assert {host: str(uri) for host, uri in identities.items()} == {"ghe.example.com": "ghe.example.com/alice-work"}


# -- backend host targeting -------------------------------------------------


def test_resolve_passes_host_to_backend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The target host must flow through to the backend leaf (HostProvider.current_user).
    captured: dict = {}

    def fake_whoami(self, *, host=None):  # noqa: ANN001, ANN202
        captured["host"] = host
        return "alice"

    monkeypatch.setattr(FakeProviders, "current_user", fake_whoami)
    _ws(tmp_path, "csp+https://ghe.example.com/dev/repo").identity.resolve()
    assert captured["host"] == "ghe.example.com"


# -- per-host identity cache -------------------------------------------------


def test_resolve_uses_fresh_cached_entry_for_matching_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _boom(self, *, host=None):  # noqa: ANN001, ANN202
        raise AssertionError("network.current_user must not be called on a fresh cache hit")

    monkeypatch.setattr(FakeProviders, "current_user", _boom)

    cached = IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=1_000_000.0)})
    clock = FixedClock(datetime.fromtimestamp(1_000_010, timezone.utc))
    u = _ws(tmp_path, cached=cached, clock=clock).identity.resolve()
    assert str(u) == "github.com/alice"


def test_resolve_ignores_stale_cached_entry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, "alice-refreshed")
    cached = IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=1_000_000.0)})
    clock = FixedClock(datetime.fromtimestamp(1_086_401, timezone.utc))
    u = _ws(tmp_path, cached=cached, clock=clock).identity.resolve()
    assert str(u) == "github.com/alice-refreshed"


def test_resolve_falls_through_when_cache_only_has_a_different_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_whoami(monkeypatch, "alice-work")
    cached = IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=1_000_000.0)})
    clock = FixedClock(datetime.fromtimestamp(1_000_010, timezone.utc))
    u = _ws(tmp_path, cached=cached, clock=clock).identity.resolve(host="ghe.example.com")
    assert str(u) == "ghe.example.com/alice-work"


def test_resolve_saves_new_host_without_evicting_a_cached_other_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression: resolving ghe.example.com used to clobber an already-cached github.com entry."""
    _patch_whoami(monkeypatch, "alice-work")
    cached = IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=1_000_000.0)})
    clock = FixedClock(datetime.fromtimestamp(1_000_010, timezone.utc))
    ws = _ws(tmp_path, cached=cached, clock=clock)
    ws.identity.resolve(host="ghe.example.com")

    persisted = ws.identity_cache().load()
    assert persisted is not None
    assert persisted.hosts["github.com"].user_id == "github.com/alice"
    assert persisted.hosts["ghe.example.com"].user_id == "ghe.example.com/alice-work"


# -- end-to-end resolution --------------------------------------------------


def test_resolve_enterprise_auto_resolves(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, "alice")
    u = _ws(tmp_path, "csp+https://ghe.example.com/dev/repo").identity.resolve()
    assert str(u) == "ghe.example.com/alice"


def test_resolve_raises_actionable_error_for_enterprise(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, None)
    with pytest.raises(UnauthenticatedError) as exc:
        _ws(tmp_path, "csp+https://ghe.example.com/dev/repo").identity.resolve()
    msg = str(exc.value)
    assert "csp config set-user-id ghe.example.com/" in msg
    assert "gh auth login --hostname ghe.example.com" in msg


def test_resolve_raises_github_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, None)
    with pytest.raises(UnauthenticatedError) as exc:
        _ws(tmp_path).identity.resolve()
    assert "csp config set-user-id github.com/" in str(exc.value)


@pytest.mark.parametrize(
    "error",
    [
        UnauthenticatedError("sign in"),
        PermissionDeniedError("denied"),
        UnavailableError("offline"),
        FileNotFoundError("gh"),
    ],
)
def test_resolution_preserves_provider_failures_without_caching_an_actor(monkeypatch, tmp_path, error):
    def fail(self, *, host=None):
        raise error

    monkeypatch.setattr(FakeProviders, "current_user", fail)
    ws = _ws(tmp_path)
    with pytest.raises(type(error)) as caught:
        ws.identity.resolve()
    assert caught.value is error
    assert ws.identity_cache().load() is None


def test_listing_identities_does_not_hide_service_unavailability(monkeypatch, tmp_path):
    error = UnavailableError("offline")

    def fail(self, *, host=None):
        raise error

    monkeypatch.setattr(FakeProviders, "current_user", fail)
    with pytest.raises(UnavailableError) as caught:
        _ws(tmp_path).identity.all()
    assert caught.value is error


def test_discovery_skips_unauthenticated_hosts_and_retains_other_accounts(monkeypatch, tmp_path):
    def whoami(self, *, host=None):
        if host == "github.com":
            raise UnauthenticatedError("sign in")
        return "alice"

    monkeypatch.setattr(FakeProviders, "configured_hosts", lambda self: ["github.com", "example.test"])
    monkeypatch.setattr(FakeProviders, "current_user", whoami)
    assert _ws(tmp_path).identity.discoverable() == {"example.test": UserUri("example.test/alice")}


# -- set_user_id + gh verification ------------------------------------------


def test_set_user_id_saves_and_verifies(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, "alice-work")
    uri, warning = _ws(tmp_path).identity.set("ghe.example.com/alice-work")
    assert warning is None
    assert str(uri) == "ghe.example.com/alice-work"
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids == {
        "ghe.example.com": "ghe.example.com/alice-work"
    }


def test_set_user_id_warns_when_gh_not_authed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, None)
    uri, warning = _ws(tmp_path).identity.set("ghe.example.com/alice-work")
    assert warning is not None
    assert "gh auth login --hostname ghe.example.com" in warning
    # Saved anyway (warn-but-save).
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids != {}


@pytest.mark.parametrize(
    "error", [UnauthenticatedError("sign in"), UnavailableError("offline", retry_after=30), FileNotFoundError("gh")]
)
def test_explicit_identity_is_saved_when_verification_fails(monkeypatch, tmp_path, error):
    def fail(self, *, host=None):
        raise error

    monkeypatch.setattr(FakeProviders, "current_user", fail)
    actor, warning = _ws(tmp_path).identity.set("example.test/alice")
    assert actor == UserUri("example.test/alice")
    assert warning == (describe(error) if isinstance(error, OperationError) else str(error))
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids == {"example.test": actor}


def test_set_user_id_warns_on_login_mismatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, "someone-else")
    _, warning = _ws(tmp_path).identity.set("github.com/alice")
    assert warning is not None
    assert "someone-else" in warning and "alice" in warning


def test_set_user_id_remove(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_whoami(monkeypatch, "alice")
    ws = _ws(tmp_path)
    ws.identity.set("github.com/alice")
    uri, warning = ws.identity.set("github.com/alice", remove=True)
    assert warning is None
    assert uri.host == "github.com"
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids == {}


@pytest.mark.parametrize("value", ["github.com/alice/extra", "github.com/a b", 42])
def test_invalid_configured_identity_cannot_fall_back_to_another_actor(tmp_path, value) -> None:
    from unittest.mock import Mock

    import yaml
    from pydantic import ValidationError

    write_config(tmp_path, "config.yml", yaml.safe_dump({"user_ids": {"github.com": value}}))
    network = Mock()
    network.current_user.return_value = "someone-else"
    ws = _ws(tmp_path, host_provider=network)
    with pytest.raises(ValidationError):
        ws.identity.resolve()
    network.current_user.assert_not_called()
    assert not (ws.cache / "user_id.json").exists()


def test_unrelated_invalid_config_preserves_authenticated_identity_fallback(tmp_path) -> None:
    from unittest.mock import Mock

    write_config(tmp_path, "config.yml", "plugin:\n  craft_hint: broken\n")
    network = Mock()
    network.current_user.return_value = "alice"
    assert _ws(tmp_path, host_provider=network).identity.resolve() == "github.com/alice"
    network.current_user.assert_called_once_with(host="github.com")


@pytest.mark.parametrize("configured", [False, True])
def test_case_preserving_identity_matches_its_host_without_actor_replacement(tmp_path, configured) -> None:
    from unittest.mock import Mock

    actor = UserUri("GitHub.COM/Alice")
    network = Mock()
    network.current_user.return_value = "someone-else"
    ws = _ws(tmp_path, user_id_override=None if configured else actor, host_provider=network)
    if configured:
        provider = CspConfigFileSystemProvider(tmp_path / "vault" / "config")
        provider.save(CspConfig(user_ids={actor.host: actor}))
    assert ws.identity.resolve(host="github.com") == actor
    network.current_user.assert_not_called()


def test_identity_map_updates_and_removal_match_host_case_without_normalizing_actor(tmp_path) -> None:
    ws = _ws(tmp_path)
    provider = ws.config_fs_provider()
    provider.save(CspConfig(user_ids={"github.com": "github.com/old"}))
    actor = UserUri("GitHub.COM/Alice")
    ws.identity.set(actor)
    assert ws.identity.configured() == {"GitHub.COM": actor}
    ws.identity.set("github.com/Alice", remove=True)
    assert ws.identity.configured() == {}


@pytest.mark.parametrize("value", ["github.com/alice/extra", "gh:alice", ""])
def test_invalid_fresh_cached_identity_cannot_select_another_actor(tmp_path, value) -> None:
    from unittest.mock import Mock

    from csp_sdk.model.errors import InvalidDataError

    from csp.workspace import Workspace

    network = Mock()
    network.current_user.return_value = "someone-else"
    ws = Workspace(root=tmp_path, host_provider=network)
    provider = ws.identity_cache()
    provider.save(IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id=value, ts=ws.clock.timestamp())}))
    before = (ws.cache / "user_id.json").read_bytes()
    with pytest.raises(InvalidDataError, match="UserUri"):
        ws.identity.resolve()
    network.current_user.assert_not_called()
    assert (ws.cache / "user_id.json").read_bytes() == before


@pytest.mark.parametrize("expired,refresh", [(True, False), (False, True)])
def test_invalid_cached_identity_can_be_explicitly_refreshed_or_expire(tmp_path, expired, refresh) -> None:
    from unittest.mock import Mock

    from csp.workspace import Workspace

    network = Mock()
    network.current_user.return_value = "alice-refreshed"
    ws = Workspace(root=tmp_path, host_provider=network)
    stamp = ws.clock.timestamp() - (86_401 if expired else 0)
    ws.identity_cache().save(IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="gh:alice", ts=stamp)}))
    actor = ws.identity.resolve(refresh=refresh)
    assert isinstance(actor, UserUri)
    assert actor == "github.com/alice-refreshed"
    network.current_user.assert_called_once_with(host="github.com")
    assert ws.identity_cache().load().hosts["github.com"].user_id == actor


def test_invalid_cached_identity_for_another_host_does_not_block_resolution(tmp_path) -> None:
    from unittest.mock import Mock

    from csp.workspace import Workspace

    network = Mock()
    network.current_user.return_value = "alice"
    ws = Workspace(root=tmp_path, host_provider=network)
    ws.identity_cache().save(
        IdentityCache(hosts={"other.example": IdentityCacheEntry(user_id="gh:alice", ts=ws.clock.timestamp())})
    )
    assert ws.identity.resolve() == "github.com/alice"
    cached = ws.identity_cache().load()
    assert cached is not None
    assert cached.hosts["other.example"].user_id == "gh:alice"


def test_no_draft_identity_is_chosen_until_one_is_set_or_init_runs(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    assert ws.identity.draft_user_uri() is None
    with pytest.raises(UnauthenticatedError, match="csp init workspace"):
        ws.identity.draft()
    assert not ws.config_fs_provider().path.exists()


def test_the_draft_backend_has_no_writer_until_an_identity_is_chosen(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    _, entry = ws.draft_server()

    assert "--user-uri" not in entry.command


def test_choosing_without_a_value_generates_and_saves_a_local_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    chosen = ws.identity.choose_draft()

    assert re.fullmatch(r"local/[0-9a-f]{12}", chosen)
    assert ws.config_fs_provider().load().draft_store.user_uri == chosen
    assert ws.identity.draft() == chosen


def test_choosing_again_keeps_the_saved_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    first = ws.identity.choose_draft()

    assert ws.identity.choose_draft() == first
    assert _ws(tmp_path).identity.choose_draft() == first


def test_an_explicit_choice_replaces_the_saved_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()

    assert ws.identity.choose_draft("github.com/alice") == UserUri("github.com/alice")
    assert ws.identity.draft() == UserUri("github.com/alice")


def test_choosing_rejects_something_that_is_not_an_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(CspError):
        ws.identity.choose_draft("alice")
    assert ws.identity.draft_user_uri() is None


def test_choosing_keeps_the_draft_store_uri(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    uri = "csp+" + (tmp_path / "elsewhere" / "store").resolve().as_uri()
    set_value(ws, "draft_store.store_uri", uri)

    ws.identity.choose_draft()

    assert ws.config_fs_provider().load().draft_store.store_uri == uri


def test_the_chosen_draft_identity_starts_the_draft_backend(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    chosen = ws.identity.choose_draft()

    _, entry = ws.draft_server()

    assert entry.command[entry.command.index("--user-uri") + 1] == chosen


def test_draft_identity_is_set_and_drives_the_draft_backend(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    set_value(ws, "draft_store.user_uri", "local/aaaaaaaaaaaa")

    assert ws.identity.draft() == UserUri("local/aaaaaaaaaaaa")
    _, entry = ws.draft_server()
    assert entry.command[entry.command.index("--user-uri") + 1] == "local/aaaaaaaaaaaa"


def test_draft_identity_can_be_removed(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    set_value(ws, "draft_store.user_uri", "local/aaaaaaaaaaaa")
    set_value(ws, "draft_store.user_uri", "null")

    assert ws.identity.draft_user_uri() is None


def test_setting_the_draft_identity_keeps_the_draft_store_uri(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    uri = str(ws.draft_store_fs_provider().uri())
    ws.config_fs_provider().save(
        ws.config_fs_provider().load().model_copy(update={"draft_store": DraftStoreConfig(store_uri=uri)})
    )

    set_value(ws, "draft_store.user_uri", "local/aaaaaaaaaaaa")

    assert str(ws.draft_store_fs_provider().uri()) == uri


@pytest.mark.parametrize("value", ["alice", "github.com/", "/alice", "csp+https://github.com/alice"])
def test_draft_identity_must_be_a_user_uri(tmp_path: Path, value: str) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="draft_store.user_uri"):
        set_value(ws, "draft_store.user_uri", value)


def test_draft_identity_can_be_a_hosted_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    set_value(ws, "draft_store.user_uri", "github.com/alice")

    assert ws.identity.draft() == UserUri("github.com/alice")
    _, entry = ws.draft_server()
    assert entry.command[entry.command.index("--user-uri") + 1] == "github.com/alice"


def test_an_explicit_override_does_not_change_the_draft_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path, user_id_override=UserUri("github.com/override"))

    ws.identity.choose_draft()

    assert ws.identity.draft() != UserUri("github.com/override")


def test_draft_store_uri_is_set_through_config_set(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    target = "csp+" + (tmp_path / "elsewhere" / "store").resolve().as_uri()

    set_value(ws, "draft_store.store_uri", target)

    assert str(ws.draft_store_fs_provider().uri()) == target


def test_draft_store_uri_set_rejects_a_value_the_provider_would_refuse(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="draft_store.store_uri"):
        set_value(ws, "draft_store.store_uri", "csp+https://github.com/alice/drafts")

    assert not ws.config_fs_provider().path.exists() or ws.config_fs_provider().load().draft_store.store_uri is None


def test_draft_store_uri_can_be_cleared(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    set_value(ws, "draft_store.store_uri", "csp+" + (tmp_path / "elsewhere" / "store").resolve().as_uri())
    set_value(ws, "draft_store.store_uri", "null")

    assert ws.config_fs_provider().load().draft_store.store_uri is None


def test_choosing_the_draft_identity_holds_the_configuration_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager

    from csp.workspace.events import Events

    events: list[str] = []
    real_load, real_save = CspConfigFileSystemProvider.load, CspConfigFileSystemProvider.save
    real_lock = Events.consent_lock

    @contextmanager
    def lock(self):
        events.append("lock")
        with real_lock(self):
            yield
        events.append("unlock")

    monkeypatch.setattr(Events, "consent_lock", lock)
    monkeypatch.setattr(CspConfigFileSystemProvider, "load", lambda self: (events.append("load"), real_load(self))[1])
    monkeypatch.setattr(
        CspConfigFileSystemProvider, "save", lambda self, config: (events.append("save"), real_save(self, config))[1]
    )

    _ws(tmp_path).identity.choose_draft()

    assert events == ["lock", "load", "save", "unlock"]


def test_choosing_the_draft_identity_does_not_undo_a_concurrent_config_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    ws = _ws(tmp_path)
    set_telemetry_enabled(ws, enabled=True)
    real_load = CspConfigFileSystemProvider.load
    other: list[threading.Thread] = []

    def load_then_start_another_writer(self):
        config = real_load(self)
        if not other:
            other.append(threading.Thread(target=lambda: set_telemetry_enabled(_ws(tmp_path), enabled=False)))
            other[0].start()
            other[0].join(timeout=0.5)
        return config

    monkeypatch.setattr(CspConfigFileSystemProvider, "load", load_then_start_another_writer)

    chosen = ws.identity.choose_draft()
    other[0].join(timeout=10)
    monkeypatch.undo()

    final = _ws(tmp_path).config_fs_provider().load()
    assert not other[0].is_alive()
    assert final.telemetry.enabled is False
    assert final.draft_store.user_uri == chosen


def test_concurrent_first_choices_agree(tmp_path: Path) -> None:
    import threading

    results: list[UserUri] = []

    def choose() -> None:
        results.append(_ws(tmp_path).identity.choose_draft())

    threads = [threading.Thread(target=choose) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(results) == 8
    assert len(set(results)) == 1
    assert _ws(tmp_path).identity.draft() == results[0]


def _file_server(ws: Workspace, name: str, prefix: str, *, writers: tuple[str, ...] = ()) -> None:
    from csp.formats.servers import StdioServerDef

    command = ["csp-backend-file", "serve", "--stdio", "--root", prefix]
    for writer in writers:
        command += ["--user-uri", writer]
    ws.servers_fs_provider().add(name, StdioServerDef(uri_prefixes=[f"csp+file://{prefix}"], command=command))


TEAM = StoreUri("csp+file:///srv/crafts/team")
OTHER = StoreUri("csp+file:///srv/other/crafts")


def test_each_store_is_written_as_the_identity_of_its_directory(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")
    set_value(ws, "user_ids", "/srv/other=github.com/bob")

    assert ws.identity.resolve_for_store(TEAM) == UserUri("github.com/alice")
    assert ws.identity.resolve_for_store(OTHER) == UserUri("github.com/bob")


def test_the_longest_directory_wins(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")
    set_value(ws, "user_ids", "/srv/crafts/team=github.com/bob")

    assert ws.identity.resolve_for_store(TEAM) == UserUri("github.com/bob")
    assert ws.identity.resolve_for_store(StoreUri("csp+file:///srv/crafts/solo")) == UserUri("github.com/alice")


def test_a_directory_covers_only_its_own_descendants(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")

    with pytest.raises(UnauthenticatedError):
        ws.identity.resolve_for_store(StoreUri("csp+file:///srv/crafts-other/team"))


def test_a_directory_key_matches_an_encoded_store_path(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/my crafts=github.com/alice")

    assert ws.identity.resolve_for_store(StoreUri("csp+file:///srv/my%20crafts/team")) == UserUri("github.com/alice")


def test_changing_the_draft_identity_does_not_change_another_stores_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")

    ws.identity.choose_draft("github.com/someone-else")

    assert ws.identity.resolve_for_store(TEAM) == UserUri("github.com/alice")


def test_a_store_with_no_identity_fails_naming_the_store_and_the_fix(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")

    with pytest.raises(UnauthenticatedError) as caught:
        ws.identity.resolve_for_store(TEAM)

    assert str(TEAM) in str(caught.value)
    assert "csp config set user_ids '/srv/crafts/team=<identity>'" in str(caught.value)


def test_file_server_launch_sets_the_default_write_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/", writers=("github.com/alice",))

    assert ws.identity.resolve_for_store(TEAM) == UserUri("github.com/alice")


def test_a_store_with_no_identity_never_borrows_the_draft_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft("github.com/alice")
    _file_server(ws, "files", "/srv/")

    with pytest.raises(UnauthenticatedError):
        ws.identity.resolve_for_store(TEAM)


def test_a_store_no_server_serves_is_refused(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")

    with pytest.raises(Exception, match="no matching trusted registration"):
        ws.identity.resolve_for_store(TEAM)


def test_a_hosted_store_on_a_non_github_server_uses_its_registration_and_never_asks_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from csp.formats.servers import StdioServerDef
    from csp.formats.store import StoreRegistration

    def forbidden(self, *, host=None):
        pytest.fail("a hosted store on a non-GitHub server asked GitHub for an identity")

    ws = _ws(tmp_path)
    ws.identity.choose_draft()
    ws.servers_fs_provider().add(
        "elsewhere", StdioServerDef(uri_prefixes=["csp+gitlab://git.example.org/"], command=["unused-test-backend"])
    )
    store = StoreUri("csp+gitlab://git.example.org/acme/crafts")
    monkeypatch.setattr(FakeProviders, "current_user", forbidden)

    with pytest.raises(UnauthenticatedError, match="servers.yml or stores.yml"):
        ws.identity.resolve_for_store(store)

    ws.config_fs_provider().save(
        ws.config_fs_provider()
        .load()
        .model_copy(update={"user_ids": {"git.example.org": UserUri("git.example.org/alice")}})
    )
    with pytest.raises(UnauthenticatedError, match="servers.yml or stores.yml"):
        ws.identity.resolve_for_store(store)
    ws.vault.stores_fs_provider().configure(StoreRegistration(store, user_uri=UserUri("git.example.org/alice")))
    assert ws.identity.resolve_for_store(store) == UserUri("git.example.org/alice")


def test_directory_identities_can_be_set_and_cleared_through_config_set(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    assert set_value(ws, "user_ids", "/srv/crafts/=github.com/alice") == "github.com/alice"
    assert ws.config_fs_provider().load().user_ids == {"/srv/crafts": UserUri("github.com/alice")}
    set_value(ws, "user_ids", "/srv/crafts=null")
    assert ws.config_fs_provider().load().user_ids == {}


def test_dots_in_a_directory_are_part_of_the_key(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    set_value(ws, "user_ids", "/srv/my.crafts/v1.2=github.com/alice")

    assert ws.config_fs_provider().load().user_ids == {"/srv/my.crafts/v1.2": UserUri("github.com/alice")}


def test_an_equals_sign_in_a_directory_is_kept(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    set_value(ws, "user_ids", "/srv/a=b/team=github.com/alice")

    assert ws.config_fs_provider().load().user_ids == {"/srv/a=b/team": UserUri("github.com/alice")}


def test_a_misparsed_identity_is_rejected(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="user_ids"):
        set_value(ws, "user_ids", "/srv/crafts=github.com/ali=ce")
    assert ws.config_fs_provider().load().user_ids == {}


def test_setting_a_directory_keeps_other_entries(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.set("github.com/alice")
    set_telemetry_enabled(ws, enabled=False)

    set_value(ws, "user_ids", "/srv/crafts=github.com/bob")

    config = ws.config_fs_provider().load()
    assert config.user_ids == {"github.com": UserUri("github.com/alice"), "/srv/crafts": UserUri("github.com/bob")}
    assert config.telemetry.enabled is False


@pytest.mark.parametrize("path", ["/srv/../crafts", "/srv//crafts", "/srv/./crafts", "srv/crafts"])
def test_a_directory_must_be_absolute_and_canonical(tmp_path: Path, path: str) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="user_ids"):
        set_value(ws, "user_ids", f"{path}=github.com/alice")
    assert ws.config_fs_provider().load().user_ids == {}


@pytest.mark.parametrize("value", ["/srv/crafts", "=github.com/alice", "/srv/crafts=", "github.com=github.com/alice"])
def test_a_directory_entry_needs_a_directory_and_an_identity(tmp_path: Path, value: str) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="user_ids"):
        set_value(ws, "user_ids", value)
    assert ws.config_fs_provider().load().user_ids == {}


@pytest.mark.parametrize("key", ["user_ids.github.com", "user_ids./srv/crafts", "user_ids."])
def test_only_the_user_ids_map_is_set_as_a_directory_entry(tmp_path: Path, key: str) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="unsupported config key"):
        set_value(ws, key, "/srv/crafts=github.com/alice")


def test_a_directory_identity_must_be_an_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)

    with pytest.raises(ValueError, match="user_ids"):
        set_value(ws, "user_ids", "/srv/crafts=alice")
    assert ws.config_fs_provider().load().user_ids == {}


def test_directory_keys_are_not_listed_as_hosts(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.identity.set("github.com/alice")
    set_value(ws, "user_ids", "/srv/crafts=github.com/bob")

    assert set(ws.identity.configured()) == {"github.com"}


def test_a_hand_written_directory_key_is_canonicalized_and_a_malformed_one_is_rejected(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    ws.config_fs_provider().path.write_text("user_ids:\n  /srv/crafts/: github.com/alice\n")
    assert ws.config_fs_provider().load().user_ids == {"/srv/crafts": UserUri("github.com/alice")}

    ws.config_fs_provider().path.write_text("user_ids:\n  /srv/../crafts: github.com/alice\n")
    with pytest.raises(ValidationError):
        ws.config_fs_provider().load()

    ws.config_fs_provider().path.write_text(
        "user_ids:\n  /srv/crafts: github.com/alice\n  /srv/crafts/: github.com/bob\n"
    )
    with pytest.raises(ValidationError):
        ws.config_fs_provider().load()


def test_a_local_host_pin_does_not_bind_the_github_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_whoami(monkeypatch, "alice")
    ws = _ws(tmp_path, "csp+https://code.example.com/acme/crafts")
    ws.identity.choose_draft("github.com/draft-owner")
    ws.identity.set("github.com/alice-home")

    assert ws.identity.write_account(StoreUri("csp+https://github.com/alice/crafts")) is None


def test_an_explicit_override_applies_to_a_file_store_but_not_the_draft_store(tmp_path: Path) -> None:
    ws = _ws(tmp_path, user_id_override=UserUri("github.com/override"))
    chosen = ws.identity.choose_draft()
    _file_server(ws, "files", "/srv/")
    set_value(ws, "user_ids", "/srv/crafts=github.com/alice")

    assert ws.identity.resolve_for_store(TEAM) == UserUri("github.com/override")
    assert ws.identity.resolve_for_store(ws.draft_store_fs_provider().uri()) == chosen


def test_the_draft_store_is_written_as_the_draft_identity(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    chosen = ws.identity.choose_draft("github.com/alice")

    assert ws.identity.resolve_for_store(ws.draft_store_fs_provider().uri()) == chosen


def test_the_revision_author_is_the_given_identity_not_a_destinations(tmp_path: Path) -> None:
    from csp.workflow.clean import _published_event

    ws = _ws(tmp_path)

    event = _published_event(ws, UserUri("github.com/alice"), "sha256:" + "a" * 64, {})

    assert event["by"] == "github.com/alice"
