"""PluginsFileSystemProvider: read-only access to plugin registry files."""

from __future__ import annotations

import json
import os
from pathlib import Path

from csp.workspace.env import is_csp_plugin_key
from csp.workspace.providers._io import resolve_dir

_CSP_PLUGIN_SUBDIR = "implementations/plugins/csp"


class PluginsFileSystemProvider:
    """Read-only access to the Claude plugin registry and plugin metadata.

    With no *home*, Claude's configuration directory is ``$CLAUDE_CONFIG_DIR`` when
    set, and ``~/.claude`` otherwise. An explicit *home* always means ``<home>/.claude``.
    """

    def __init__(self, home: Path | None = None, data_home: Path | None = None) -> None:
        self._home = resolve_dir(home) if home is not None else Path.home()
        self._data_home = resolve_dir(data_home) if data_home is not None else self._home / ".local" / "share"
        configured = None if home is not None else os.environ.get("CLAUDE_CONFIG_DIR")
        self._claude_dir = Path(configured) if configured else self._home / ".claude"

    def _enabled_plugin_keys(self) -> set[str]:
        settings = self._claude_dir / "settings.json"
        try:
            data = json.loads(settings.read_text())
        except (OSError, json.JSONDecodeError):
            return set()
        enabled_map = data.get("enabledPlugins") or {}
        return {k for k, v in enabled_map.items() if v}

    def find_installed_csp_root(self) -> Path | None:
        """Search ``installed_plugins.json`` for the active CSP plugin root.

        Multiple CSP plugin variants (stable, canary, a local dev marketplace)
        can be installed side by side, but only one is ever enabled at a time.
        Cross-references ``settings.json``'s ``enabledPlugins`` map to pick
        that one, rather than assuming the stable ``csp@craft-sharing-protocol``
        key -- otherwise a disabled variant's stale cached path wins.

        Returns the resolved plugin root directory, or ``None`` when not found.
        """
        installed = self._claude_dir / "plugins" / "installed_plugins.json"
        if not installed.exists():
            return None
        try:
            data = json.loads(installed.read_text())
        except (OSError, json.JSONDecodeError):
            return None

        plugins = data.get("plugins", {})
        csp_keys = [k for k in plugins if is_csp_plugin_key(k)]
        if not csp_keys:
            return None

        enabled = self._enabled_plugin_keys()
        key = next((k for k in csp_keys if k in enabled), None)
        if key is None:
            if len(csp_keys) == 1:
                key = csp_keys[0]
            else:
                return None

        entries = plugins.get(key) or []
        if not entries:
            return None
        try:
            p = Path(entries[-1]["installPath"])
        except (KeyError, TypeError):
            return None
        if (p / ".claude-plugin" / "plugin.json").exists():
            return p
        nested = p / _CSP_PLUGIN_SUBDIR
        if (nested / ".claude-plugin" / "plugin.json").exists():
            return nested
        return None

    def find_devin_csp_root(self) -> Path | None:
        """Find the CSP plugin root Devin has installed, from its ``plugins/lock.json``.

        Devin caches each plugin at ``plugins/cache/<dir>/<version_dir>``, where
        ``version_dir`` is recorded per plugin in ``lock.json``. The ``<dir>``
        name is a hash, so scan for the one that holds the CSP plugin.
        """
        plugins_dir = self._data_home / "devin" / "cli" / "plugins"
        try:
            resolved = json.loads((plugins_dir / "lock.json").read_text()).get("resolved") or []
        except (OSError, json.JSONDecodeError, AttributeError):
            return None
        for entry in resolved:
            if not isinstance(entry, dict) or entry.get("name") != "csp":
                continue
            version_dir = entry.get("version_dir")
            if not isinstance(version_dir, str) or not version_dir:
                continue
            for candidate in sorted((plugins_dir / "cache").glob(f"*/{version_dir}")):
                if (candidate / ".claude-plugin" / "plugin.json").exists():
                    return candidate
                nested = candidate / _CSP_PLUGIN_SUBDIR
                if (nested / ".claude-plugin" / "plugin.json").exists():
                    return nested
        return None

    def plugin_version(self, root: Path) -> str:
        """Read the ``version`` field from ``plugin.json`` under *root*."""
        plugin_json = root / ".claude-plugin" / "plugin.json"
        try:
            return json.loads(plugin_json.read_text()).get("version", "unknown")
        except (OSError, json.JSONDecodeError):
            return "unknown"

    def repository(self, root: Path) -> str | None:
        """Read the ``repository`` field from ``plugin.json`` under *root*, or ``None``."""
        plugin_json = root / ".claude-plugin" / "plugin.json"
        try:
            value = json.loads(plugin_json.read_text()).get("repository")
        except (OSError, json.JSONDecodeError):
            return None
        return value or None

    def channel(self, root: Path) -> str:
        """Classify a resolved plugin root by release channel.

        Marketplace installs cache each channel under a directory named after
        the plugin entry in ``.claude-plugin/marketplace.json``: ``csp`` for
        stable, ``csp-canary`` for the ``main``-tracking channel. Anything
        else (a local dev marketplace entry, or a raw source-tree checkout
        not run through a plugin cache) is treated as ``dev``.
        """
        name = root.parent.name
        if name == "csp":
            return "release"
        if name == "csp-canary":
            return "canary"
        return "dev"
