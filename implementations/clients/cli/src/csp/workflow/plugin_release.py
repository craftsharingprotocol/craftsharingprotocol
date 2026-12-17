"""Check whether a newer CSP plugin release exists than the one installed.

The CLI status command and SessionStart hook check the repository declared
in the installed plugin's ``plugin.json``.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from pydantic import BaseModel

from csp.ops.version import semver_gt
from csp.providers.github.gh import published_release_tags
from csp.providers.github.github_urls import parse_repo_url
from csp.workspace import Workspace
from csp.workspace.cache import LatestReleaseCache
from csp.workspace.env import resolve_plugin_root
from csp.workspace.providers.plugins_fs import PluginsFileSystemProvider

_log = logging.getLogger(__name__)

FAILED_LOOKUP_TTL_SECONDS = 6 * 60 * 60
"""How long a failed lookup is reused before GitHub is tried again (a successful one is reused 24h)."""

RELEASE_CHECK_TIMEOUT_SECONDS = 5.0
"""Seconds to wait for GitHub before giving up: the check runs on SessionStart, so a hung network must not stall it."""


def _plugin_release_version(tag: str) -> str | None:
    match = re.fullmatch(r"(?:csp--)?v((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))", tag)
    return match[1] if match is not None else None


class LatestReleaseStatus(BaseModel):
    """Result of a latest-release check. ``checked`` is False whenever no
    comparison could be made (wrong channel, unresolvable repo, network
    failure, ...); *reason* explains why."""

    checked: bool = False
    reason: str = ""
    channel: str = ""
    installed_version: str = ""
    latest_version: str = ""
    update_available: bool = False
    repo: str = ""


def check_latest_release(
    ws: Workspace, *, plugin_root: Path | None = None, refresh: bool = False
) -> LatestReleaseStatus:
    """Compare the installed plugin version against the latest CSP plugin release on GitHub.

    Only meaningful on the ``release`` channel: ``canary`` tracks ``main`` and
    ``dev`` is a local checkout, neither has a fixed release to fall behind.
    Every lookup is cached, a failed one too: a successful lookup for 24h
    (see ``Workspace.latest_release_cache``), a failed one for
    ``FAILED_LOOKUP_TTL_SECONDS`` (6h), so an offline session start does not
    retry GitHub every time yet recovers within hours. Pass *refresh* to
    bypass the cache and check now.
    """
    provider = PluginsFileSystemProvider()
    root = plugin_root or resolve_plugin_root(os.environ.get("CLAUDE_PLUGIN_ROOT"))
    if root is None:
        return LatestReleaseStatus(reason="plugin root not found")

    channel = provider.channel(root)
    installed_version = provider.plugin_version(root)
    if installed_version == "unknown":
        return LatestReleaseStatus(channel=channel, reason="plugin.json unreadable")

    if channel != "release":
        return LatestReleaseStatus(channel=channel, installed_version=installed_version, reason="channel")

    repository_url = provider.repository(root)
    parsed = parse_repo_url(repository_url) if repository_url else None
    if parsed is None:
        return LatestReleaseStatus(
            channel=channel, installed_version=installed_version, reason="repository unresolvable"
        )
    host, slug = parsed
    repo = f"{host}/{slug}"

    cache = ws.latest_release_cache()
    cached = None if refresh else cache.load()
    if cached is None or not _cached_lookup_usable(cached, now=ws.clock.timestamp()):
        cached = _lookup_latest_release(slug, host=host, ts=ws.clock.timestamp())
        try:
            cache.save(cached)
        except OSError:
            # An unwritable cache costs a retry next time; it must not fail the check.
            _log.debug("could not save latest-release cache", exc_info=True)
    latest_version = _plugin_release_version(cached.tag_name) if cached.tag_name is not None else None
    if latest_version is None:
        return LatestReleaseStatus(
            channel=channel, installed_version=installed_version, repo=repo, reason=cached.reason or "network"
        )

    return LatestReleaseStatus(
        checked=True,
        channel=channel,
        installed_version=installed_version,
        latest_version=latest_version,
        update_available=semver_gt(latest_version, installed_version),
        repo=repo,
    )


def _cached_lookup_usable(cached: LatestReleaseCache, *, now: float) -> bool:
    """Whether a loaded (so under 24h old) cache entry can stand in for a lookup.

    A failed lookup is reused only for ``FAILED_LOOKUP_TTL_SECONDS``.
    """
    if cached.tag_name is None:
        return now - cached.ts <= FAILED_LOOKUP_TTL_SECONDS
    return _plugin_release_version(cached.tag_name) is not None


def _lookup_latest_release(slug: str, *, host: str, ts: float) -> LatestReleaseCache:
    """Look up the latest plugin release tag on GitHub, recording a failure as ``tag_name=None``."""
    tags = published_release_tags(slug, host=host, timeout=RELEASE_CHECK_TIMEOUT_SECONDS)
    if tags is None:
        return LatestReleaseCache(ts=ts, reason="network")
    releases = {tag: version for tag in tags if (version := _plugin_release_version(tag)) is not None}
    if not releases:
        return LatestReleaseCache(ts=ts, reason="no plugin release")
    tag_name = max(releases, key=lambda tag: tuple(map(int, releases[tag].split("."))))
    return LatestReleaseCache(ts=ts, tag_name=tag_name)
