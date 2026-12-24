"""Tests for the unified environment health-check registry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.formats.servers import StdioServerDef
from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input
from csp.workflow.config import set_value
from csp.workflow.document_validation import ValidationResult
from csp.workflow.health import Severity, required_file_checks, run_health_checks, run_workspace_checks
from csp.workflow.security_auditor import default_registry
from csp.workspace import Workspace
from csp.workspace.vault import display_path
from tests.fakes import FakeProviders, register_destination


@pytest.fixture(autouse=True)
def isolate_gh_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GH_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")


def _minimal_workspace(tmp_path: Path) -> Workspace:
    """A workspace with every required file/dir present, so only the checks
    under test surface."""
    root = Workspace(root=tmp_path / ".csp")
    root.identity.choose_draft()
    root.auditors_fs_provider().init(default_registry())
    root.servers_fs_provider().add(
        "github", StdioServerDef(uri_prefixes=["csp+https://"], command=["csp-backend-github", "serve", "--stdio"])
    )
    (root.vault.root / ".git").mkdir(parents=True, exist_ok=True)
    for f in [
        root.vault.stores_yml,
        root.events.path("csp.craft.loaded"),
    ]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("stores: {}\n" if f == root.vault.stores_yml else "")
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    workspace_path = display_path(root.root)
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "plugins": ["csp"],
                "sandbox": {"filesystem": {"allowWrite": [workspace_path]}},
                "permissions": {"allow": [f"Read({workspace_path}/**)", f"Edit({workspace_path}/**)"]},
            }
        )
    )
    return root


def _by_id(checks: list, check_id: str):  # noqa: ANN001, ANN202
    return next((c for c in checks if c.id == check_id), None)


class TestRequiredFileChecks:
    def test_missing_file_reported_as_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")

        checks = run_health_checks(ws, plugin=True)
        ids = {c.id for c in checks}
        assert "vault" in ids
        for c in checks:
            if c.id in dict(required_file_checks(ws)):
                assert c.severity == Severity.error
                assert c.fix_command == "csp init workspace"

    def test_workspace_health_does_not_require_a_publishing_store(self, tmp_path: Path) -> None:
        ws = Workspace(root=tmp_path / ".csp")
        ids = dict(required_file_checks(ws))
        assert "published-store" not in ids
        assert "published-profile" not in ids
        assert "PROFILE.md" not in ids

    def test_labels_match_the_init_skill_contract(self, tmp_path: Path) -> None:
        """Readiness findings use stable IDs for the session hook."""
        ws = Workspace(root=tmp_path / ".csp")
        ids = {check_id for check_id, _ in required_file_checks(ws)}
        assert ids == {
            "workspace",
            "vault",
            "stores.yml",
            "analytics-dir",
            "config.yml",
            "auditors.yml",
        }


class TestRecordedPackageVersion:
    def test_package_version_change_is_not_a_workspace_health_failure(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        ws.version_fs_provider().write("0.0.1")

        assert _by_id(run_health_checks(ws, network=False), "version") is None


class TestAuthCheck:
    def test_file_only_workspace_does_not_inspect_github_identity(self, monkeypatch, tmp_path: Path) -> None:
        from csp_sdk.model import StoreUri

        from csp import __version__
        from csp.workflow.init import check_workspace, run_workspace_init

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (ws.vault.root / ".git").rmdir()
        assert run_workspace_init(ws).success
        ws.version_fs_provider().write(__version__)
        ws.servers_fs_provider().path.unlink()
        ws.servers_fs_provider().add(
            "local", StdioServerDef(uri_prefixes=["csp+file://"], command=["unused-test-backend"])
        )
        ws.vault.stores_fs_provider().configure(
            StoreRegistration(StoreUri.from_path(tmp_path / "store"), destination=True)
        )

        def forbidden(*args):
            pytest.fail("file-only health inspected GitHub identity")

        monkeypatch.setattr("csp.workflow.health._check_auth", forbidden)
        monkeypatch.setattr("csp.workflow.health._check_identity_coverage", forbidden)
        monkeypatch.setattr("csp.providers.github.gh.get_username", forbidden)
        assert run_health_checks(ws) == []
        assert check_workspace(ws).ready

    def test_not_authenticated_is_an_interactive_error(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: None)

        register_destination(ws.vault.stores_fs_provider(), StoreRegistration(parse_store_input("alice/crafts")))
        check = _by_id(run_health_checks(ws, plugin=True), "auth")
        assert check is not None
        assert check.severity == Severity.error
        assert check.fix_command == "gh auth login"
        assert check.interactive is True

    def test_authenticated_reports_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")

        assert _by_id(run_health_checks(ws, plugin=True), "auth") is None


class TestIdentityCoverageCheck:
    """Only a multi-host setup has a real coverage gap -- discovery's
    no-``identity_hosts`` fallback already covers the single-host case."""

    def _write_hosts_yml(self, tmp_path: Path, hosts: list[str]) -> None:
        gh_dir = tmp_path / ".config" / "gh"
        gh_dir.mkdir(parents=True, exist_ok=True)
        (gh_dir / "hosts.yml").write_text("\n".join(f"{h}:" for h in hosts))

    def test_single_host_reports_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")

        assert _by_id(run_health_checks(ws, plugin=True), "identity-coverage") is None

    def test_multi_host_none_pinned_reports_count_and_fix(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        self._write_hosts_yml(tmp_path, ["github.com", "ghe.example.com"])
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr(
            "csp.providers.github.gh.get_username",
            lambda host=None: {"github.com": "alice", "ghe.example.com": "alice-work"}[host or "github.com"],
        )

        check = _by_id(run_health_checks(ws, plugin=True), "identity-coverage")
        assert check is not None
        assert check.severity == Severity.warning
        assert "0 of 2" in check.message
        assert "github.com" in check.message and "ghe.example.com" in check.message
        assert "csp config set-user-id github.com/alice" in check.fix_command
        assert "csp config set-user-id ghe.example.com/alice-work" in check.fix_command

    def test_multi_host_partially_pinned_reports_only_missing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from csp.workspace.config import CspConfig

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        self._write_hosts_yml(tmp_path, ["github.com", "ghe.example.com"])
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr(
            "csp.providers.github.gh.get_username",
            lambda host=None: {"github.com": "alice", "ghe.example.com": "alice-work"}[host or "github.com"],
        )
        ws.config_fs_provider().save(CspConfig(user_ids={"github.com": "github.com/alice"}))

        check = _by_id(run_health_checks(ws, plugin=True), "identity-coverage")
        assert check is not None
        assert "1 of 2" in check.message
        assert "ghe.example.com" in check.message
        assert "github.com" not in check.message.split("cover: ")[1]

    def test_multi_host_fully_pinned_reports_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from csp.workspace.config import CspConfig

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        self._write_hosts_yml(tmp_path, ["github.com", "ghe.example.com"])
        ws = _minimal_workspace(tmp_path)
        monkeypatch.setattr(
            "csp.providers.github.gh.get_username",
            lambda host=None: {"github.com": "alice", "ghe.example.com": "alice-work"}[host or "github.com"],
        )
        ws.config_fs_provider().save(
            CspConfig(
                user_ids={
                    "github.com": "github.com/alice",
                    "ghe.example.com": "ghe.example.com/alice-work",
                }
            )
        )

        assert _by_id(run_health_checks(ws, plugin=True), "identity-coverage") is None


class TestHookEnabledCheck:
    def test_canary_channel_key_reports_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # enabledPlugins keyed by a release channel other than stable "csp"
        # (e.g. "csp-canary@craft-sharing-protocol") must still satisfy the check.
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"csp-canary@craft-sharing-protocol": True}})
        )

        assert _by_id(run_health_checks(ws, plugin=True), "hook-enabled") is None

    def test_disabled_plugin_is_reported(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"csp-canary@craft-sharing-protocol": False}})
        )

        check = _by_id(run_health_checks(ws, plugin=True), "hook-enabled")
        assert check is not None
        assert check.severity == Severity.warning

    def test_plugin_dir_in_the_environment_reports_nothing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugin_dir = tmp_path / "plugin"
        plugin_dir.mkdir()
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CSP_PLUGIN_DIR", str(plugin_dir))
        ws = _minimal_workspace(tmp_path)

        assert _by_id(run_health_checks(ws, plugin=True), "hook-enabled") is None

    def test_a_plugin_dir_that_does_not_exist_is_still_reported(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setenv("CSP_PLUGIN_DIR", str(tmp_path / "missing"))
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"csp-canary@craft-sharing-protocol": False}})
        )

        assert _by_id(run_health_checks(ws, plugin=True), "hook-enabled") is not None

    def test_the_report_names_the_settings_file_it_read(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"csp-canary@craft-sharing-protocol": False}})
        )

        check = _by_id(run_health_checks(ws, plugin=True), "hook-enabled")
        assert check is not None
        assert display_path(ws.claude_settings) in check.message


class TestWorkspacePermissionsCheck:
    """CSP subagents spawned via the Agent tool from inside the user's own
    session (extract)
    can't receive interactive tool-approval prompts, so a missing Read/Edit
    rule on the workspace root fails them silently -- their reads aren't
    confined to the vault. `csp init plugin` grants this; this
    check is the fallback for a workspace initialized before that existed."""

    def test_missing_permissions_are_reported(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"plugins": ["csp"]}))

        check = _by_id(run_health_checks(ws, plugin=True), "workspace-permissions")
        assert check is not None
        assert check.severity == Severity.warning
        assert check.fix_command == "csp init plugin"

    def test_granted_permissions_report_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)

        assert _by_id(run_health_checks(ws, plugin=True), "workspace-permissions") is None

    def test_declined_permissions_report_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"plugins": ["csp"]}))
        set_value(ws, "plugin.workspace_permissions.enabled", "false")

        assert _by_id(run_health_checks(ws, plugin=True), "workspace-permissions") is None

    def test_unreadable_config_does_not_count_as_declined(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"plugins": ["csp"]}))
        ws.config_fs_provider().path.write_text("plugin:\n  workspace_permissions: false\n")

        assert _by_id(run_health_checks(ws, plugin=True), "workspace-permissions") is not None


class TestHealthyWorkspace:
    def test_core_health_does_not_require_plugin_integration(self, monkeypatch, tmp_path: Path) -> None:
        import csp.workflow.health as health
        from csp import __version__

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        ws.version_fs_provider().write(__version__)

        def forbidden(*args):
            pytest.fail("core health inspected optional plugin settings")

        for name in (
            "_check_plugin_version",
            "_check_plugin_active",
            "_check_hook_enabled",
            "_check_workspace_permissions",
        ):
            monkeypatch.setattr(health, name, forbidden)
        assert run_health_checks(ws, network=False) == []

    def test_no_checks_when_everything_is_fine(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from csp import __version__

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        ws.version_fs_provider().write(__version__)
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")
        monkeypatch.setattr("csp.workflow.health.resolve_plugin_root", lambda _hint=None: tmp_path / "plugin")

        assert run_health_checks(ws, plugin=True) == []


class TestValidationCheck:
    @pytest.mark.parametrize("status", ["invalid", "incomplete"])
    def test_native_failures_are_errors(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: str) -> None:
        from csp.workflow.health import _check_validation

        ws = Workspace(root=tmp_path)
        results = [
            ValidationResult("draft-store", "store_metadata", status),
            ValidationResult("preferences.yml", "preferences", "invalid"),
        ]
        monkeypatch.setattr("csp.workflow.health.validate_standard_files", lambda _ws: iter(results))
        check = _check_validation(ws)
        assert check is not None
        assert check.severity == Severity.error
        assert check.message == "1 Store Metadata failed validation, 1 Preferences failed validation"

    def test_valid_files_report_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from csp.workflow.health import _check_validation

        monkeypatch.setattr(
            "csp.workflow.health.validate_standard_files",
            lambda _ws: iter([ValidationResult("draft-store", "store_metadata")]),
        )
        assert _check_validation(Workspace(root=tmp_path)) is None


class TestNetworkFlag:
    """`network=False` skips every gh-backed check (auth, identity-coverage,
    store-topics) for a fast, offline read of local setup completeness --
    e.g. `csp init plugin --check` in the SessionStart hook, which
    can't afford a live gh round trip on every session start."""

    def test_network_false_skips_gh_backed_checks(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        fake = FakeProviders()

        ws = Workspace(root=tmp_path / ".csp", **fake.dependencies())
        ws.vault.stores_fs_provider().init()
        ws.vault.stores_fs_provider().upsert_all(
            [StoreRegistration(parse_store_input("alice/my-crafts"), alias="default")]
        )

        def _boom_username(host=None):  # noqa: ANN001, ANN202
            raise AssertionError("gh.get_username must not be called when network=False")

        monkeypatch.setattr("csp.providers.github.gh.get_username", _boom_username)

        checks = run_health_checks(ws, plugin=True, network=False)

        ids = {c.id for c in checks}
        assert "auth" not in ids
        assert "identity-coverage" not in ids
        assert not any(cid.startswith("store-topics") for cid in ids)

    def test_network_true_still_runs_gh_backed_checks(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """Contrast case: proves the network=False test above isn't passing by
        accident (e.g. a check that never runs either way) -- the default
        (network=True) path does reach gh and reports unauthenticated."""
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        with ws.mutate_stores() as provider:
            register_destination(provider, StoreRegistration(parse_store_input("alice/crafts")))
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: None)

        checks = run_health_checks(ws, plugin=True)  # network=True default

        assert _by_id(checks, "auth") is not None


class TestConfigParseCheck:
    """A present-but-invalid config.yml is otherwise completely silent.

    Every caller of CspConfigFileSystemProvider.load() catches
    (OSError, ValueError) and degrades to schema defaults, and telemetry
    resolution fails closed on the same exception, so an invalid file silently
    discards the user's feature settings and opts the install out of telemetry
    with nothing reported anywhere.
    """

    def test_flat_bool_feature_key_is_reported_as_an_error(self, tmp_path: Path) -> None:
        """A feature written as a bare bool fails validation."""
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin:\n  craft_hint: true\n")

        checks = run_health_checks(ws, plugin=True, network=False)
        config_checks = [c for c in checks if c.id == "config"]

        assert len(config_checks) == 1
        assert config_checks[0].severity is Severity.error

    def test_the_message_names_the_offending_key_and_the_consequences(self, tmp_path: Path) -> None:
        """The key path is what makes the hand-edit a one-liner, and the
        consequence line is why a user should care before they see it break."""
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin:\n  craft_hint: true\n")

        check = next(c for c in run_health_checks(ws, plugin=True, network=False) if c.id == "config")

        assert "plugin.craft_hint" in check.message
        assert "telemetry" in check.message
        assert str(ws.config_fs_provider().path) in check.message

    def test_it_offers_no_fix_command_because_none_works(self, tmp_path: Path) -> None:
        """`csp config set` loads the file before writing, so it refuses to run
        until the file already parses. Advertising it as the fix would send the
        user in a circle."""
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin:\n  craft_hint: true\n")

        check = next(c for c in run_health_checks(ws, plugin=True, network=False) if c.id == "config")

        assert check.fix_command is None
        assert check.interactive is True

    def test_malformed_yaml_is_reported_too(self, tmp_path: Path) -> None:
        """read_yaml raises ValueError on a syntax error, not just a schema one."""
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin: [unclosed\n")

        assert any(c.id == "config" for c in run_health_checks(ws, plugin=True, network=False))

    def test_a_valid_config_reports_nothing(self, tmp_path: Path) -> None:
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin:\n  craft_hint:\n    enabled: true\n")

        assert not any(c.id == "config" for c in run_health_checks(ws, plugin=True, network=False))

    def test_an_absent_config_reports_nothing(self, tmp_path: Path) -> None:
        """Absent is a legitimate pre-init state, not a broken file. It does
        disable telemetry, deliberately, so the user has seen the opt-out first."""
        ws = _minimal_workspace(tmp_path)
        path = ws.config_fs_provider().path
        if path.exists():
            path.unlink()

        assert not any(c.id == "config" for c in run_health_checks(ws, plugin=True, network=False))

    def test_a_comments_only_config_reports_nothing(self, tmp_path: Path) -> None:
        """What a fresh `csp init` actually writes: the one key it sets is
        already the schema default, so nothing is persisted but the header."""
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("# CSP local configuration.\n")

        assert not any(c.id == "config" for c in run_health_checks(ws, plugin=True, network=False))

    def test_invalid_config_makes_workspace_unready(self, tmp_path: Path) -> None:
        from csp.workflow.init import check_workspace

        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("plugin:\n  craft_hint: true\n")

        assert "config" in [finding.id for finding in check_workspace(ws).findings]


class TestPluginVersionCheck:
    def _plugin_root(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str) -> Path:
        root = tmp_path / "plugin"
        (root / ".claude-plugin").mkdir(parents=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": version}))
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
        return root

    def _check(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):  # noqa: ANN202
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.setattr("csp.providers.github.gh.get_username", lambda host=None: "alice")
        return _by_id(run_health_checks(_minimal_workspace(tmp_path), network=False, plugin=True), "plugin-version")

    def test_matching_versions_report_nothing(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        from csp import __version__

        self._plugin_root(monkeypatch, tmp_path, __version__)
        assert self._check(monkeypatch, tmp_path) is None

    def test_older_plugin_says_to_update_the_plugin(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self._plugin_root(monkeypatch, tmp_path, "0.0.1")
        check = self._check(monkeypatch, tmp_path)
        assert check.severity == Severity.error
        assert "'0.0.1'" in check.message
        assert "update the csp plugin" in check.message
        assert check.fix_command is None

    def test_newer_plugin_points_at_the_cli_installer(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        root = self._plugin_root(monkeypatch, tmp_path, "999.0.0")
        check = self._check(monkeypatch, tmp_path)
        assert "reinstall csp" in check.message
        assert check.fix_command == f"bash {root / 'scripts' / 'install_csp_cli.sh'} --force"
        assert check.interactive is True


class TestDraftIdentityCheck:
    def test_a_workspace_without_a_draft_identity_is_unready(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from csp.workflow.init import check_workspace

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        set_value(ws, "draft_store.user_uri", "null")

        check = _by_id(run_health_checks(ws, network=False), "draft-identity")

        assert check is not None
        assert check.fix_command == "csp init workspace"
        assert "draft-identity" in [finding.id for finding in check_workspace(ws).findings]

    def test_a_chosen_draft_identity_is_not_reported(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)

        assert _by_id(run_health_checks(ws, network=False), "draft-identity") is None

    def test_an_unreadable_config_is_not_reported_as_a_missing_identity(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = _minimal_workspace(tmp_path)
        ws.config_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.config_fs_provider().path.write_text("draft_store: [not, a, mapping]\n")

        assert _by_id(run_health_checks(ws, network=False), "draft-identity") is None

    def test_workspace_stays_unready_after_initialization_fails_on_the_identity(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from csp.workflow.init import check_workspace, run_workspace_init

        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        ws = Workspace(root=tmp_path / ".csp")

        failed = run_workspace_init(ws, "alice")
        assert failed.success is False
        assert "draft-identity" in [finding.id for finding in check_workspace(ws).findings]

        assert run_workspace_init(ws).success is True
        assert "draft-identity" not in [finding.id for finding in check_workspace(ws).findings]


class TestAuditorRegistry:
    def _registry(self, ws: Workspace, text: str) -> None:
        ws.auditors_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
        ws.auditors_fs_provider().path.write_text(text)

    def test_missing_registry_points_to_init(self, tmp_path: Path) -> None:
        ws = _minimal_workspace(tmp_path)
        ws.auditors_fs_provider().path.unlink()
        check = _by_id(run_workspace_checks(ws), "auditors.yml")
        assert check is not None and check.severity == Severity.error
        assert check.fix_command == "csp init workspace"

    def test_invalid_registry_names_the_file_to_edit(self, tmp_path: Path) -> None:
        ws = _minimal_workspace(tmp_path)
        self._registry(ws, "schema_version: 1\nauditors: {}\n")
        check = _by_id(run_workspace_checks(ws), "auditors.yml")
        assert check is not None and check.interactive and check.fix_command is None
        assert str(ws.auditors_fs_provider().path) in check.message

    def test_a_stale_default_interpreter_gets_the_exact_command(self, tmp_path: Path) -> None:
        ws = _minimal_workspace(tmp_path)
        stale = tmp_path / "old-venv" / "bin" / "python3"
        self._registry(
            ws,
            "schema_version: 1\nauditors:\n  security:\n"
            f"    command: [{json.dumps(str(stale))}, -m, csp.workflow.security_auditor]\n    version: '1'\n",
        )
        check = _by_id(run_workspace_checks(ws), "auditor-security")
        assert check is not None and check.interactive and check.fix_command is None
        assert json.dumps(default_registry().auditors["security"].command) in check.message

    @pytest.mark.parametrize("command", ["[no-such-auditor-program]", "[./policy.sh]"])
    def test_an_unresolvable_custom_command_is_reported(self, tmp_path: Path, command: str) -> None:
        ws = _minimal_workspace(tmp_path)
        (ws.root / "policy.sh").write_text("#!/bin/sh\n")
        self._registry(ws, f"schema_version: 1\nauditors:\n  policy:\n    command: {command}\n    version: '1'\n")
        check = _by_id(run_workspace_checks(ws), "auditor-policy")
        assert check is not None and "Edit its command" in check.message

    def test_programs_on_path_and_beside_the_registry_resolve(self, tmp_path: Path) -> None:
        ws = _minimal_workspace(tmp_path)
        script = ws.vault.config_dir / "bin" / "policy"
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        self._registry(
            ws,
            "schema_version: 1\nauditors:\n"
            "  a:\n    command: [bash, policy.sh]\n    version: '1'\n"
            "  b:\n    command: [bin/policy]\n    version: '1'\n",
        )
        assert not [c for c in run_workspace_checks(ws) if c.id.startswith("auditor")]


def test_a_stale_pinned_default_keeps_its_host_in_the_fix(tmp_path: Path) -> None:
    ws = _minimal_workspace(tmp_path)
    stale = tmp_path / "old-venv" / "bin" / "python3"
    ws.auditors_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
    ws.auditors_fs_provider().path.write_text(
        "schema_version: 1\nauditors:\n  security-codex:\n"
        f"    command: [{json.dumps(str(stale))}, -m, csp.workflow.security_auditor, --host, codex]\n"
        "    version: '1'\n"
    )
    check = next(c for c in run_workspace_checks(ws) if c.id == "auditor-security-codex")
    fixed = [*default_registry().auditors["security"].command, "--host", "codex"]
    assert json.dumps(fixed) in check.message
