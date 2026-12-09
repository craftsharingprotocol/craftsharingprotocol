"""Tests for PluginsFileSystemProvider."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider


def _make_plugin_root(base: Path, name: str) -> Path:
    root = base / name
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "0.12.0"}))
    return root


def _write_installed_plugins(home: Path, plugins: dict[str, Path]) -> None:
    registry_dir = home / ".claude" / "plugins"
    registry_dir.mkdir(parents=True, exist_ok=True)
    data = {"plugins": {key: [{"installPath": str(path)}] for key, path in plugins.items()}}
    (registry_dir / "installed_plugins.json").write_text(json.dumps(data))


def _write_settings(home: Path, enabled_plugins: dict[str, bool]) -> None:
    claude_dir = home / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    (claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": enabled_plugins}))


class TestClaudeConfigDirectory:
    def test_registry_and_settings_come_from_claude_config_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "home"
        isolated = tmp_path / "isolated" / "claude"
        real_root = _make_plugin_root(tmp_path / "cache", "csp-real")
        isolated_root = _make_plugin_root(tmp_path / "cache", "csp-isolated")
        _write_installed_plugins(home, {"csp@craft-sharing-protocol": real_root})
        registry = isolated / "plugins"
        registry.mkdir(parents=True)
        (registry / "installed_plugins.json").write_text(
            json.dumps({"plugins": {"csp-dev@csp-dev": [{"installPath": str(isolated_root)}]}})
        )
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(isolated))

        assert PluginsFileSystemProvider().find_installed_csp_root() == isolated_root

    def test_an_isolated_config_dir_without_a_plugin_finds_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "home"
        _write_installed_plugins(home, {"csp@craft-sharing-protocol": _make_plugin_root(tmp_path, "csp-real")})
        (tmp_path / "isolated").mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "isolated"))

        assert PluginsFileSystemProvider().find_installed_csp_root() is None

    def test_default_is_the_dot_claude_directory_of_the_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _make_plugin_root(tmp_path / "cache", "csp-real")
        _write_installed_plugins(tmp_path, {"csp@craft-sharing-protocol": root})
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

        assert PluginsFileSystemProvider().find_installed_csp_root() == root

    def test_an_explicit_home_ignores_the_environment(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        root = _make_plugin_root(tmp_path / "cache", "csp-real")
        _write_installed_plugins(tmp_path, {"csp@craft-sharing-protocol": root})
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "elsewhere"))

        assert PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root() == root


class TestFindInstalledCspRoot:
    def test_finds_plugin_in_a_repository_install(self, tmp_path: Path) -> None:
        checkout = tmp_path / "checkout"
        root = _make_plugin_root(checkout, "implementations/plugins/csp")
        _write_installed_plugins(tmp_path, {"csp@craft-sharing-protocol": checkout})

        assert PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root() == root

    @pytest.mark.parametrize("subdir", ["csp-plugin/csp", "claude-plugins/csp"])
    def test_ignores_retired_repository_layouts(self, tmp_path: Path, subdir: str) -> None:
        checkout = tmp_path / "checkout"
        _make_plugin_root(checkout, subdir)
        _write_installed_plugins(tmp_path, {"csp@craft-sharing-protocol": checkout})

        assert PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root() is None

    def test_prefers_enabled_variant_over_disabled_stable(self, tmp_path: Path) -> None:
        stable_root = _make_plugin_root(tmp_path / "cache", "csp-stable")
        dev_root = _make_plugin_root(tmp_path / "cache", "csp-dev-variant")
        _write_installed_plugins(
            tmp_path,
            {"csp@craft-sharing-protocol": stable_root, "csp-dev@csp-dev": dev_root},
        )
        _write_settings(tmp_path, {"csp@craft-sharing-protocol": False, "csp-dev@csp-dev": True})

        found = PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root()

        assert found == dev_root

    def test_falls_back_to_sole_entry_when_settings_missing(self, tmp_path: Path) -> None:
        root = _make_plugin_root(tmp_path / "cache", "csp-only")
        _write_installed_plugins(tmp_path, {"csp@craft-sharing-protocol": root})

        found = PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root()

        assert found == root

    def test_returns_none_when_multiple_installed_and_none_enabled(self, tmp_path: Path) -> None:
        stable_root = _make_plugin_root(tmp_path / "cache", "csp-stable")
        canary_root = _make_plugin_root(tmp_path / "cache", "csp-canary-variant")
        _write_installed_plugins(
            tmp_path,
            {"csp@craft-sharing-protocol": stable_root, "csp-canary@craft-sharing-protocol": canary_root},
        )
        _write_settings(tmp_path, {"csp@craft-sharing-protocol": False, "csp-canary@craft-sharing-protocol": False})

        found = PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root()

        assert found is None

    def test_returns_none_when_registry_missing(self, tmp_path: Path) -> None:
        assert PluginsFileSystemProvider(home=tmp_path).find_installed_csp_root() is None


class TestChannel:
    def test_stable_channel(self, tmp_path: Path) -> None:
        root = tmp_path / "cache" / "craft-sharing-protocol" / "csp" / "0.12.0"
        root.mkdir(parents=True)
        assert PluginsFileSystemProvider().channel(root) == "release"

    def test_canary_channel(self, tmp_path: Path) -> None:
        root = tmp_path / "cache" / "craft-sharing-protocol" / "csp-canary" / "0.12.0"
        root.mkdir(parents=True)
        assert PluginsFileSystemProvider().channel(root) == "canary"

    def test_local_dev_marketplace_channel(self, tmp_path: Path) -> None:
        root = tmp_path / "cache" / "csp-dev" / "csp-dev" / "0.12.0"
        root.mkdir(parents=True)
        assert PluginsFileSystemProvider().channel(root) == "dev"

    def test_raw_source_tree_checkout_is_dev(self, tmp_path: Path) -> None:
        root = tmp_path / "implementations/plugins/csp"
        root.mkdir(parents=True)
        assert PluginsFileSystemProvider().channel(root) == "dev"


class TestRepository:
    def test_reads_repository_field(self, tmp_path: Path) -> None:
        root = tmp_path / "plugin"
        (root / ".claude-plugin").mkdir(parents=True)
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps(
                {"version": "0.12.0", "repository": "https://github.com/craftsharingprotocol/craftsharingprotocol"}
            )
        )
        assert (
            PluginsFileSystemProvider().repository(root)
            == "https://github.com/craftsharingprotocol/craftsharingprotocol"
        )

    def test_reflects_enterprise_mirror(self, tmp_path: Path) -> None:
        root = tmp_path / "plugin"
        (root / ".claude-plugin").mkdir(parents=True)
        (root / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"version": "0.12.0", "repository": "https://ghe.example.com/dev/csp"})
        )
        assert PluginsFileSystemProvider().repository(root) == "https://ghe.example.com/dev/csp"

    def test_none_when_field_absent(self, tmp_path: Path) -> None:
        root = tmp_path / "plugin"
        (root / ".claude-plugin").mkdir(parents=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "0.12.0"}))
        assert PluginsFileSystemProvider().repository(root) is None

    def test_none_when_plugin_json_missing(self, tmp_path: Path) -> None:
        root = tmp_path / "plugin"
        root.mkdir(parents=True)
        assert PluginsFileSystemProvider().repository(root) is None


def _write_devin_lock(data_home: Path, version_dir: str, name: str = "csp") -> Path:
    plugins_dir = data_home / "devin" / "cli" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "lock.json").write_text(json.dumps({"resolved": [{"name": name, "version_dir": version_dir}]}))
    return plugins_dir


class TestFindDevinCspRoot:
    def test_finds_plugin_in_a_repository_install(self, tmp_path: Path) -> None:
        data_home = tmp_path / "data"
        plugins_dir = _write_devin_lock(data_home, "0.14.0")
        root = _make_plugin_root(plugins_dir / "cache" / "hashed-dir" / "0.14.0", "implementations/plugins/csp")

        assert PluginsFileSystemProvider(home=tmp_path, data_home=data_home).find_devin_csp_root() == root

    @pytest.mark.parametrize("subdir", ["csp-plugin/csp", "claude-plugins/csp"])
    def test_ignores_retired_repository_layouts(self, tmp_path: Path, subdir: str) -> None:
        data_home = tmp_path / "data"
        plugins_dir = _write_devin_lock(data_home, "0.14.0")
        _make_plugin_root(plugins_dir / "cache" / "hashed-dir" / "0.14.0", subdir)

        assert PluginsFileSystemProvider(home=tmp_path, data_home=data_home).find_devin_csp_root() is None

    def test_finds_the_cached_version_named_in_the_lock(self, tmp_path: Path) -> None:
        data_home = tmp_path / "data"
        plugins_dir = _write_devin_lock(data_home, "0.13.4")
        root = _make_plugin_root(plugins_dir / "cache" / "hashed-dir", "0.13.4")

        found = PluginsFileSystemProvider(home=tmp_path, data_home=data_home).find_devin_csp_root()

        assert found == root

    def test_ignores_other_plugins_in_the_lock(self, tmp_path: Path) -> None:
        data_home = tmp_path / "data"
        plugins_dir = _write_devin_lock(data_home, "1.0.0", name="other")
        _make_plugin_root(plugins_dir / "cache" / "hashed-dir", "1.0.0")

        assert PluginsFileSystemProvider(home=tmp_path, data_home=data_home).find_devin_csp_root() is None

    def test_returns_none_without_a_lock(self, tmp_path: Path) -> None:
        assert PluginsFileSystemProvider(home=tmp_path, data_home=tmp_path / "data").find_devin_csp_root() is None
