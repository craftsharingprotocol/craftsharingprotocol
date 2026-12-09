"""Workspace-local state: the single ``Workspace`` handle.

``Workspace`` (== ``~/.csp``) is the one handle threaded through commands and
services. It exposes the private repo via :attr:`Workspace.vault` and the
top-level local regenerable paths directly.

Public API: ``Workspace``, ``Vault``, ``default_workspace()``, ``get_workspace()``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from csp_sdk.model.identity import UserUri

from csp.clock import Clock, SystemClock
from csp.providers.github.host import GitHubHostProvider
from csp.providers.protocols import AuditorRunner, HostProvider
from csp.workspace.root import default_root, logs_path
from csp.workspace.vault import Vault, resolve_vault_root

if TYPE_CHECKING:
    from csp_sdk.model.identity import StoreUri as SdkStoreUri

    from csp.formats.servers import ServerDef
    from csp.workspace.cache import IdentityCache, LatestReleaseCache
    from csp.workspace.env import Config
    from csp.workspace.events import Events
    from csp.workspace.identity import Identity
    from csp.workspace.providers.auditors_fs import AuditorsFileSystemProvider
    from csp.workspace.providers.cache_fs import TimedCacheFileSystemProvider, ValidatedCacheFileSystemProvider
    from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
    from csp.workspace.providers.craft_scratch_fs import CraftScratchFileSystemProvider
    from csp.workspace.providers.draft_store_fs import DraftStoreFileSystemProvider
    from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
    from csp.workspace.providers.host_sessions_fs import HostSessionsFileSystemProvider
    from csp.workspace.providers.mining_fs import MiningCheckpointFileSystemProvider
    from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider
    from csp.workspace.providers.servers_fs import ServersFileSystemProvider
    from csp.workspace.providers.stores_fs import StoresFileSystemProvider
    from csp.workspace.providers.version_fs import VersionFileSystemProvider
    from csp.workspace.usage import Usage

__all__ = ["Workspace", "default_workspace", "get_workspace"]


@dataclass(frozen=True)
class Workspace:
    """Single entry point for a CSP install: location + vault + stores + local files.

    ``Workspace`` is the one handle threaded through commands and services. It
    owns the install location (``root`` == ``~/.csp``), exposes the private repo
    via :attr:`vault`, the configured stores via :attr:`stores`, and the
    top-level local regenerable paths (logs, cache, version) directly.
    Construct via ``default_workspace()`` or ``get_workspace(ctx)``.

    ``vault`` and ``stores`` are cached after the first access. Call
    ``invalidate_stores()`` after mutating ``stores.yml`` to force a fresh read
    on the next access to ``stores``.
    """

    root: Path
    clock: Clock = field(default_factory=SystemClock, compare=False, hash=False)
    # Resolved once at construction (from --user-uri flag or CSP_USER_URI env var).
    # Service functions read this instead of reaching for the env directly.
    user_id_override: UserUri | None = field(default=None, compare=False, hash=False)
    # Optional test/embedder override. Normal CLI use resolves Claude Code's
    # config directory from CLAUDE_CONFIG_DIR (or ~/.claude) at access time.
    claude_config_dir: Path | None = field(default=None, compare=False, hash=False, kw_only=True)
    host_provider: HostProvider = field(default_factory=GitHubHostProvider, compare=False, hash=False)
    # Mutable cache inside a frozen dataclass: the dict reference is immutable;
    # its contents are not. hash=False keeps __hash__ based on root alone.
    _cache: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False, hash=False)

    @contextmanager
    def access(self) -> Iterator[None]:
        """Hold workspace access across a command, MCP tool, or background operation."""
        from csp.workspace.providers.workspace_upgrade_fs import WorkspaceUpgradeFileSystemProvider

        with WorkspaceUpgradeFileSystemProvider(self.root).access():
            yield

    @contextmanager
    def inspect(self) -> Iterator[None]:
        """Hold workspace access for a command that must not change it: refuse, never upgrade."""
        from csp.workspace.providers.workspace_upgrade_fs import WorkspaceUpgradeFileSystemProvider

        with WorkspaceUpgradeFileSystemProvider(self.root).inspect():
            yield

    # -- vault (private repo) -----------------------------------------------

    @property
    def vault(self) -> Vault:
        """The private git repo, resolved once per workspace."""
        if "vault" not in self._cache:
            self._cache["vault"] = Vault(resolve_vault_root(self.root))
        return self._cache["vault"]

    @contextmanager
    def mutate_stores(self) -> "Iterator[StoresFileSystemProvider]":
        """Yield the stores provider for one change to the store registrations."""
        yield self.vault.stores_fs_provider()

    @property
    def analytics_dir(self) -> Path:
        return self.vault.analytics_dir

    # -- top-level local regenerable files ----------------------------------

    @property
    def cache(self) -> Path:
        return self.root / ".cache"

    def identity_cache(self) -> "ValidatedCacheFileSystemProvider[IdentityCache]":
        """Return a typed cache provider for ``user_id.json``.

        Freshness is per-host (each ``IdentityCacheEntry`` ages out on its own
        ``ts``), not file-level, so this has no TTL gate of its own -- see
        :meth:`csp.workspace.identity.Identity.resolve`.
        """
        from csp.workspace.cache import IdentityCache
        from csp.workspace.providers.cache_fs import ValidatedCacheFileSystemProvider

        return ValidatedCacheFileSystemProvider(
            self.cache / "user_id.json",
            IdentityCache,
            lambda _: True,
        )

    def latest_release_cache(self) -> "TimedCacheFileSystemProvider[LatestReleaseCache]":
        """Return a typed cache provider for ``latest_release.json``."""
        from csp.workspace.cache import LatestReleaseCache
        from csp.workspace.providers.cache_fs import TimedCacheFileSystemProvider

        return TimedCacheFileSystemProvider(
            self.cache / "latest_release.json",
            LatestReleaseCache,
            ttl_seconds=24 * 60 * 60,
            clock=self.clock,
        )

    @property
    def logs_dir(self) -> Path:
        return logs_path(self.root)

    @property
    def usage(self) -> "Usage":
        """Craft usage reports for this workspace."""
        from csp.workspace.usage import Usage

        return Usage(self)

    @property
    def events(self) -> "Events":
        """Event-collection domain object (record/pending/drain) over this workspace."""
        return self.events_for()

    def events_for(self, environ: Mapping[str, str] | None = None) -> "Events":
        """Build the event-collection domain object with an optional environment."""
        from csp.workspace.events import Events

        return Events(self, environ)

    @property
    def identity(self) -> "Identity":
        """Local-user identity domain object (resolve/set) over this workspace."""
        from csp.workspace.identity import Identity

        return Identity(self, host_provider=self.host_provider, clock=self.clock)

    @property
    def config(self) -> "Config":
        """Resolved-runtime-environment domain object (env/key) over this workspace."""
        from csp.workspace.env import Config

        return Config(self)

    def version_fs_provider(self) -> "VersionFileSystemProvider":
        """Return a ``VersionFileSystemProvider`` for ``<root>/.version``."""
        from csp.workspace.providers.version_fs import VersionFileSystemProvider

        return VersionFileSystemProvider(self.root)

    def config_fs_provider(self) -> "CspConfigFileSystemProvider":
        """Return a ``CspConfigFileSystemProvider`` for ``<root>/vault/config/config.yml``."""
        from csp.workspace.providers.config_fs import CspConfigFileSystemProvider

        return CspConfigFileSystemProvider(self.vault.config_dir)

    def servers_fs_provider(self) -> "ServersFileSystemProvider":
        """Return a ``ServersFileSystemProvider`` for ``<root>/vault/config/servers.yml``."""
        from csp.workspace.providers.servers_fs import ServersFileSystemProvider

        return ServersFileSystemProvider(self.vault.config_dir)

    def auditors_fs_provider(self) -> "AuditorsFileSystemProvider":
        """Return an ``AuditorsFileSystemProvider`` for ``<root>/vault/config/auditors.yml``."""
        from csp.workspace.providers.auditors_fs import AuditorsFileSystemProvider

        return AuditorsFileSystemProvider(self.vault.config_dir)

    def auditor_runner(self) -> AuditorRunner:
        """Return the runner that starts each registered auditor."""
        from csp.providers.auditor_process import SubprocessAuditorRunner

        return SubprocessAuditorRunner()

    def rpc_servers(self, drafts: bool = False) -> "dict[str, ServerDef]":
        """Return the servers.yml entries, with the draft store attached when *drafts* is set.

        Raises ``ValueError`` for an invalid ``draft_store.store_uri``, a draft root that cannot be created,
        or an entry that cannot serve the draft store. The store is attached without a writer
        until ``draft_store.user_uri`` is set.
        """
        if not drafts:
            return dict(self.servers_fs_provider().load().servers)
        return self._attached_draft()[1]

    def draft_server(self) -> "tuple[str, ServerDef]":
        """Return the name and entry of the server that serves the draft store.

        A configured entry serving the draft store's scheme is extended with the drafts root.
        Otherwise the file backend is started for it under the name ``file``.
        """
        name, servers = self._attached_draft()
        return name, servers[name]

    def _attached_draft(self) -> "tuple[str, dict[str, ServerDef]]":
        from csp.ops.draft_store import with_draft

        provider = self.draft_store_fs_provider()
        provider.prepare()
        creator = self.identity.draft_user_uri()
        return with_draft(self.servers_fs_provider().load().servers, provider.path().parent, creator)

    def is_draft_store(self, store: "SdkStoreUri") -> bool:
        """Whether *store* is the draft store. An invalid ``draft_store.store_uri`` names no store, so it is false."""
        if store.scheme != "csp+file":
            return False
        try:
            return store == self.draft_store_fs_provider().uri()
        except ValueError:
            return False

    def draft_store_fs_provider(self) -> "DraftStoreFileSystemProvider":
        """Return a ``DraftStoreFileSystemProvider`` for the store named by ``draft_store.store_uri``."""
        from csp.workspace.providers.draft_store_fs import DraftStoreFileSystemProvider

        return DraftStoreFileSystemProvider(self.vault.drafts_dir, self.config_fs_provider())

    def scratch_fs_provider(self) -> "ScratchFileSystemProvider":
        """Return a ``ScratchFileSystemProvider`` for ``<root>/.scratch``."""
        from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider

        return ScratchFileSystemProvider(self.root / ".scratch", self.clock)

    def craft_scratch_fs_provider(self) -> "CraftScratchFileSystemProvider":
        """Return a ``CraftScratchFileSystemProvider`` over ``<root>/.scratch/crafts``."""
        from csp.workspace.providers.craft_scratch_fs import CraftScratchFileSystemProvider

        return CraftScratchFileSystemProvider(self.scratch_fs_provider())

    def fetched_fs_provider(self) -> "FetchedFileSystemProvider":
        """Return a ``FetchedFileSystemProvider`` for ``<root>/.cache/crafts``."""
        from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider

        return FetchedFileSystemProvider(self.cache / "crafts", self.scratch_fs_provider())

    def host_sessions_fs_provider(self) -> "HostSessionsFileSystemProvider":
        """Return a ``HostSessionsFileSystemProvider`` over the transcripts the agent hosts keep."""
        from csp.workspace.providers.host_sessions_fs import HostSessionsFileSystemProvider

        return HostSessionsFileSystemProvider(
            claude_projects=Path(os.environ.get("CSP_CLAUDE_SESSIONS_DIR") or self.claude_config / "projects"),
            devin_agent_logs=Path(
                os.environ.get("DEVIN_AGENT_LOGS_DIR")
                or Path.home() / ".local" / "share" / "devin" / "cli" / "agent_logs"
            ),
            clock=self.clock,
        )

    def mining_fs_provider(self) -> "MiningCheckpointFileSystemProvider":
        """Return a ``MiningCheckpointFileSystemProvider`` for ``<root>/vault/data/mining``."""
        from csp.workspace.providers.mining_fs import MiningCheckpointFileSystemProvider

        return MiningCheckpointFileSystemProvider(self.vault.data_dir / "mining", self.clock)

    # -- external tool paths -------------------------------------------------

    @property
    def claude_config(self) -> Path:
        if self.claude_config_dir is not None:
            return self.claude_config_dir
        return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))

    @property
    def claude_settings(self) -> Path:
        return self.claude_config / "settings.json"


def default_workspace(*, clock: Clock | None = None) -> Workspace:
    """Return ``Workspace`` rooted at the default location."""
    return Workspace(
        root=default_root(),
        clock=clock or SystemClock(),
        user_id_override=UserUri(value) if (value := os.environ.get("CSP_USER_URI")) is not None else None,
    )


def get_workspace(ctx: object, *, access: bool = True) -> Workspace:
    """Read the context's workspace, opening its access gate before returning it.

    ``access=False`` is for location checks that do not read workspace state.
    """
    import click

    c: click.Context | None = ctx if isinstance(ctx, click.Context) else None
    while c is not None:
        if isinstance(c.obj, dict) and "workspace" in c.obj:
            workspace = c.obj["workspace"]
            if access and (opener := c.obj.get("open_workspace")):
                opener(workspace)
            return workspace
        c = c.parent
    return default_workspace()
