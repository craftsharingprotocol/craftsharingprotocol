"""Tests for the ``Workspace`` single entry point.

Verifies that ``Workspace`` exposes the store-registry verbs (pairing stores
with their on-disk ``Store``), that ``get_workspace`` resolves from a
Click context chain (falling back to the default root), and that the vault and
top-level local paths resolve correctly.
"""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from csp.formats.store import StoreRegistration
from csp.store_uri import parse_store_input
from csp.workspace import (
    Vault,
    Workspace,
    default_workspace,
    get_workspace,
)
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from tests.fakes import register_destination


def _write_stores_yml(vault: Path) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    provider = StoresFileSystemProvider(vault)
    store = StoreRegistration(parse_store_input("alice/csp-published"))
    register_destination(provider, store)
    provider.upsert(StoreRegistration(parse_store_input("bob/csp-published")))


def test_workspace_path_resolution(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    assert ws.root == tmp_path
    assert ws.cache == tmp_path / ".cache"
    assert ws.logs_dir == tmp_path / "logs"
    assert isinstance(ws.vault, Vault)
    assert ws.vault.stores_yml == ws.vault.config_dir / "stores.yml"


def test_vault_is_memoized(tmp_path: Path) -> None:
    """Accessing ``vault`` twice returns the same ``Vault`` object."""
    ws = Workspace(root=tmp_path)
    assert ws.vault is ws.vault


def test_get_workspace_resolves_from_context(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    ctx = click.Context(click.Command("root"))
    ctx.obj = {"workspace": ws}
    assert get_workspace(ctx) is ws


def test_get_workspace_resolves_from_parent_context(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path)
    parent = click.Context(click.Command("root"))
    parent.obj = {"workspace": ws}
    child = click.Context(click.Command("child"), parent=parent)
    child.obj = {}
    assert get_workspace(child) is ws


def test_get_workspace_falls_back_to_default() -> None:
    ctx = click.Context(click.Command("root"))
    ctx.obj = {}
    resolved = get_workspace(ctx)
    assert resolved.root == default_workspace().root


def test_claude_settings_uses_explicit_config_dir_over_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "env-claude"))
    ws = Workspace(root=tmp_path, claude_config_dir=tmp_path / "explicit-claude")
    assert ws.claude_settings == tmp_path / "explicit-claude" / "settings.json"


def test_claude_settings_falls_back_to_claude_config_dir_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "env-claude"))
    ws = Workspace(root=tmp_path)
    assert ws.claude_settings == tmp_path / "env-claude" / "settings.json"


def test_claude_settings_defaults_to_home_dot_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path)
    assert ws.claude_settings == tmp_path / ".claude" / "settings.json"
