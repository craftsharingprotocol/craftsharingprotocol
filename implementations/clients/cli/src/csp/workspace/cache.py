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
    """Cached latest GitHub release tag for the CSP plugin itself.

    Refreshed from published GitHub plugin releases. TTL-based (24h by
    default) to stay well under GitHub's unauthenticated rate limit.
    """

    tag_name: str
