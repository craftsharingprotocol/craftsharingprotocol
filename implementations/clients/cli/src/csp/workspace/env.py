"""CSP environment resolution.

Assembles the full CSP runtime environment from existing sources:
CLAUDE_PLUGIN_ROOT, ~/.csp/ layout, and plugin.json.
Nothing is written. This is a read-only resolver.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from csp.ops.config import assemble_env
from csp.ops.config import (
    resolve_key as _resolve_key_core,
)
from csp.workspace import Workspace
from csp.workspace.analytics_enablement import notice_current, telemetry_consented
from csp.workspace.config import CspConfig

_log = logging.getLogger(__name__)


def is_csp_plugin_key(key: str) -> bool:
    """Match ``csp`` and its release channels (e.g. ``csp-canary``) by plugin name.

    ``installed_plugins.json``/``enabledPlugins`` keys are
    ``<plugin-name>@<marketplace-name>``; the plugin name is ``csp`` on the
    stable channel and ``csp-<channel>`` on others (see
    ``.claude-plugin/marketplace.json``), so match on that prefix rather than
    requiring an exact ``"csp"`` name.
    """
    name = key.split("@", 1)[0]
    return name == "csp" or name.startswith("csp-")


def resolve_plugin_root(plugin_root_hint: str | None = None) -> Path | None:
    """Resolve the CSP plugin root directory.

    Priority:
    1. *plugin_root_hint* (caller-injected, typically from CLAUDE_PLUGIN_ROOT env var)
    2. Devin's plugin registry, when ``AI_AGENT`` names Devin
    3. installed_plugins.json lookup (marketplace install)
    4. Source tree walk (dev installs)

    Devin does not set CLAUDE_PLUGIN_ROOT for its exec calls, so on a machine
    that also has Claude Code installed, step 3 would resolve Claude's copy.
    """
    env = plugin_root_hint
    if env:
        p = Path(env)
        if p.exists():
            return p

    from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider

    provider = PluginsFileSystemProvider()
    if os.environ.get("AI_AGENT", "").startswith("devin_"):
        found = provider.find_devin_csp_root()
        if found is not None:
            return found

    found = provider.find_installed_csp_root()
    if found is not None:
        return found

    return _source_tree_plugin_root()


def _source_tree_plugin_root() -> Path | None:
    """Return the plugin in the same source checkout as this CLI, or ``None`` for a packaged install."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "implementations/plugins/csp"
        if (candidate / ".claude-plugin" / "plugin.json").exists():
            return candidate
    return None


def _plugin_version(plugin_root: Path) -> str:
    from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider

    return PluginsFileSystemProvider().plugin_version(plugin_root)


def _csp_version(ws: Workspace) -> str:
    return ws.version_fs_provider().read()


def resolve_env(ws: Workspace) -> dict[str, Any]:
    """Assemble the full CSP environment dict."""
    plugin_root = resolve_plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT"))
    plugin_version = _plugin_version(plugin_root) if plugin_root else "unknown"
    plugin_root_str = str(plugin_root) if plugin_root else "unknown"

    config_provider = ws.config_fs_provider()
    try:
        config = config_provider.load()
        has_config = config_provider.exists()
    except (OSError, ValueError):
        _log.debug("config: could not load workspace settings, using implementation defaults")
        config = CspConfig()
        has_config = False

    telemetry = config.telemetry.model_dump(by_alias=True, exclude_none=True)
    telemetry["enabled"] = has_config and telemetry_consented(config.telemetry)
    telemetry["notice_pending"] = has_config and config.telemetry.enabled and not notice_current(config.telemetry)

    draft_store = config.draft_store.model_dump(by_alias=True)
    if draft_store["store_uri"] is None:
        draft_store["store_uri"] = str(ws.draft_store_fs_provider().default_uri())

    return assemble_env(
        csp_version=_csp_version(ws),
        workspace=str(ws.root),
        plugin=config.plugin.model_dump(by_alias=True),
        telemetry=telemetry,
        draft_store=draft_store,
        paths={
            "config-yml": str(ws.config_fs_provider().path),
            "stores-yml": str(ws.vault.stores_yml),
            "declines": str(ws.vault.declines_fs_provider().directory),
        },
        plugin_root_str=plugin_root_str,
        plugin_version=plugin_version,
    )


def resolve_key(key: str, ws: Workspace) -> str | None:
    """Resolve a single dotted key from the CSP environment.

    Returns the value as a string, or None if the key is unknown.
    """
    return _resolve_key_core(resolve_env(ws), key)


class Config:
    """Resolved-runtime-environment domain object over a workspace.

    Exposed as ``Workspace.config``; assembles the ``csp config get`` environment
    (versions, paths) by reading the install and
    delegating the pure assembly to ``ops.config``.
    """

    def __init__(self, ws: Workspace) -> None:
        self._ws = ws

    def env(self) -> dict[str, Any]:
        """The full resolved CSP runtime environment."""
        return resolve_env(self._ws)

    def key(self, key: str) -> str | None:
        """One dotted key from the environment, or ``None`` if unknown."""
        return resolve_key(key, self._ws)
