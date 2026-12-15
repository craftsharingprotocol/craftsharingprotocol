"""Workspace-local typed cache envelopes."""

from __future__ import annotations

from pydantic import BaseModel, Field

from csp.formats.cache import TimedCachePayload

__all__ = [
    "TimedCachePayload",
    "IdentityCacheEntry",
    "IdentityCache",
    "LatestReleaseCache",
]


class IdentityCacheEntry(BaseModel):
    """One host's cached identity, refreshed via ``gh api user``.

    ``user_id`` is the canonical ``<host>/<username>`` string. ``ts`` is its own write timestamp so each
    host's entry ages out independently.
    """

    user_id: str
    ts: float


class IdentityCache(BaseModel):
    """Cached identities, keyed by host.

    A single install can have stores, collaborators, or contributions across
    more than one GitHub host, each with its own resolved login. Keying by
    host (rather than one global slot) means resolving one host's identity
    never evicts another host's cached entry. Freshness (24h TTL by default)
    is checked per entry against its own ``ts`` -- see
    :meth:`csp.workspace.identity.Identity.resolve`.
    """

    hosts: dict[str, IdentityCacheEntry] = Field(default_factory=dict)


class LatestReleaseCache(TimedCachePayload):
    """Cached outcome of the last latest-release lookup for the CSP plugin itself.

    Every lookup attempt is recorded, failed ones included, so the release
    check does not reach GitHub at every session start. The file-level TTL
    (24h) applies to successful lookups; a failed one is retried sooner (see
    ``csp.workflow.plugin_release.FAILED_LOOKUP_TTL_SECONDS``). ``tag_name``
    is the latest plugin release tag found; ``None`` means the last attempt
    failed, and ``reason`` then holds why (the same reason the failed check
    reported). Files written before failures were recorded hold only ``ts``
    and ``tag_name`` and load as successful lookups.
    """

    tag_name: str | None = None
    reason: str = ""
