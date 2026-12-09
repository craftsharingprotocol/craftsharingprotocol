"""Workspace vault model."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from csp.workspace.providers.stores_fs import STORES_YML_FILE

if TYPE_CHECKING:
    from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider
    from csp.workspace.providers.declines_fs import DeclinesFileSystemProvider
    from csp.workspace.providers.stores_fs import StoresFileSystemProvider

_VAULT_DIRNAME = "vault"
_CONFIG_DIRNAME = "config"
_DATA_DIRNAME = "data"


def display_path(path: Path) -> str:
    """Render *path* for display, abbreviating the home directory to ``~``."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def resolve_vault_root(csp_root: Path) -> Path:
    """Return the workspace vault root."""
    return csp_root / _VAULT_DIRNAME


@dataclass(frozen=True)
class Vault:
    """The private local directory (``~/.csp/vault``) for workspace records.

    It owns paths and provider factories for sessions, candidate folders,
    craft state, ``stores.yml``, ranking settings and declines. Providers own
    the actual I/O; paths here are for display and provider construction only.
    """

    root: Path

    @property
    def config_dir(self) -> Path:
        """The user's configuration: ``config.yml``, ``stores.yml``, ``servers.yml``, ``auditors.yml``."""
        return self.root / _CONFIG_DIRNAME

    @property
    def data_dir(self) -> Path:
        """The user's data: craft state, declines, analytics events, drafts and mining checkpoints."""
        return self.root / _DATA_DIRNAME

    @property
    def craft_state(self) -> Path:
        """For display and logging only; do not use for direct I/O."""
        return self.data_dir / "craft-state"

    @property
    def analytics_dir(self) -> Path:
        return self.data_dir / "analytics"

    @property
    def drafts_dir(self) -> Path:
        """The directory holding the built-in draft store (``store/``)."""
        return self.data_dir / "drafts"

    @property
    def stores_yml(self) -> Path:
        return self.config_dir / STORES_YML_FILE

    def craft_state_fs_provider(self) -> "CraftStateFileSystemProvider":
        """Return the provider for per-craft local state: preferences, audit verdicts, import state."""
        from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider

        return CraftStateFileSystemProvider(self.craft_state)

    def stores_fs_provider(self) -> "StoresFileSystemProvider":
        """Return a ``StoresFileSystemProvider`` rooted at this vault."""
        from csp.workspace.providers.stores_fs import StoresFileSystemProvider

        return StoresFileSystemProvider(self.config_dir)

    def declines_fs_provider(self) -> "DeclinesFileSystemProvider":
        """Return the provider for independent search and publishing decisions."""
        from csp.workspace.providers.declines_fs import DeclinesFileSystemProvider

        return DeclinesFileSystemProvider(self.data_dir)
