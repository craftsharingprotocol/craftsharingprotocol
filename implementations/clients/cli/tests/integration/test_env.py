"""Tests for csp.workspace.env."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from csp_sdk.model import UserUri

from csp.workspace import Workspace, env
from csp.workspace.env import is_csp_plugin_key


def test_environment_is_available_without_a_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(env, "resolve_plugin_root", lambda *_: None)
    ws = Workspace(root=tmp_path, user_id_override=UserUri("github.com/alice"))
    resolved = env.resolve_env(ws)
    assert resolved["csp"]["workspace"] == str(tmp_path)
    assert resolved["plugin"]["root"] == "unknown"
    assert resolved["plugin"]["version"] == "unknown"
    assert resolved["plugin"]["craft_hint"] == {"enabled": True}
    assert "identity" not in resolved
    assert "search" not in resolved


class TestIsCspPluginKey:
    def test_matches_stable_and_channel_variants(self) -> None:
        assert is_csp_plugin_key("csp@craft-sharing-protocol")
        assert is_csp_plugin_key("csp-canary@craft-sharing-protocol")
        assert is_csp_plugin_key("csp-dev@csp-dev")

    def test_rejects_unrelated_plugin(self) -> None:
        assert not is_csp_plugin_key("toolkit@agent-plugins-internal")


class TestSourceTreePluginRoot:
    def test_finds_this_checkouts_plugin(self) -> None:
        root = env._source_tree_plugin_root()

        assert root is not None
        assert (root / ".claude-plugin" / "plugin.json").is_file()
        assert Path(env.__file__).resolve().is_relative_to(root.parent.parent)


class TestResolvePluginRootOnDevin:
    def _install_both(self, home: Path) -> tuple[Path, Path]:
        claude_root = home / "claude-cache" / "csp"
        (claude_root / ".claude-plugin").mkdir(parents=True)
        (claude_root / ".claude-plugin" / "plugin.json").write_text('{"version": "0.13.2"}')
        registry = home / ".claude" / "plugins"
        registry.mkdir(parents=True)
        (registry / "installed_plugins.json").write_text(
            json.dumps({"plugins": {"csp@craft-sharing-protocol": [{"installPath": str(claude_root)}]}})
        )
        plugins_dir = home / ".local" / "share" / "devin" / "cli" / "plugins"
        devin_root = plugins_dir / "cache" / "hashed-dir" / "0.13.4"
        (devin_root / ".claude-plugin").mkdir(parents=True)
        (devin_root / ".claude-plugin" / "plugin.json").write_text('{"version": "0.13.4"}')
        (plugins_dir / "lock.json").write_text(json.dumps({"resolved": [{"name": "csp", "version_dir": "0.13.4"}]}))
        return claude_root, devin_root

    def test_devin_session_resolves_devins_plugin_not_claudes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, devin_root = self._install_both(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("AI_AGENT", "devin_3000.11.92_agent")

        assert env.resolve_plugin_root(None) == devin_root

    def test_other_hosts_still_resolve_claudes_plugin(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        claude_root, _ = self._install_both(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("AI_AGENT", "claude-code_2.1_agent")

        assert env.resolve_plugin_root(None) == claude_root
