"""Check whether a newer CSP plugin release exists than the one installed.

The CLI status command and SessionStart hook check the repository declared
in the installed plugin's ``plugin.json``.
"""

from __future__ import annotations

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
    The latest-release lookup is cached 24h (see ``Workspace.latest_release_cache``)
    to stay well under GitHub's unauthenticated rate limit; pass *refresh* to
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
    latest_version = _plugin_release_version(cached.tag_name) if cached is not None else None
    if latest_version is None:
        tags = published_release_tags(slug, host=host)
        if tags is None:
            return LatestReleaseStatus(
                channel=channel, installed_version=installed_version, repo=repo, reason="network"
            )
        releases = {tag: version for tag in tags if (version := _plugin_release_version(tag)) is not None}
        if not releases:
            return LatestReleaseStatus(
                channel=channel, installed_version=installed_version, repo=repo, reason="no plugin release"
            )
        tag_name = max(releases, key=lambda tag: tuple(map(int, releases[tag].split("."))))
        latest_version = releases[tag_name]
        cache.save(LatestReleaseCache(ts=ws.clock.timestamp(), tag_name=tag_name))

    return LatestReleaseStatus(
        checked=True,
        channel=channel,
        installed_version=installed_version,
        latest_version=latest_version,
        update_available=semver_gt(latest_version, installed_version),
        repo=repo,
    )
