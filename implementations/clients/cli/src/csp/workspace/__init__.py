"""Workspace-local state and generated local file models."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from csp.formats.craft_loaded import CraftLoadedEvent as CraftLoadedEvent
    from csp.workspace.cache import IdentityCache as IdentityCache
    from csp.workspace.cache import LatestReleaseCache as LatestReleaseCache
    from csp.workspace.cache import TimedCachePayload as TimedCachePayload
    from csp.workspace.config import CspConfig as CspConfig
    from csp.workspace.store_registry import StoreEntry as StoreEntry
    from csp.workspace.store_registry import StoresConfig as StoresConfig
    from csp.workspace.vault import Vault as Vault
    from csp.workspace.workspace import Workspace as Workspace
    from csp.workspace.workspace import default_workspace as default_workspace
    from csp.workspace.workspace import get_workspace as get_workspace

_EXPORTS = {
    "CspConfig": "csp.workspace.config",
    "IdentityCache": "csp.workspace.cache",
    "LatestReleaseCache": "csp.workspace.cache",
    "StoreEntry": "csp.workspace.store_registry",
    "StoresConfig": "csp.workspace.store_registry",
    "TimedCachePayload": "csp.workspace.cache",
    "CraftLoadedEvent": "csp.formats.craft_loaded",
    "Vault": "csp.workspace.vault",
    "Workspace": "csp.workspace.workspace",
    "default_workspace": "csp.workspace.workspace",
    "get_workspace": "csp.workspace.workspace",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
