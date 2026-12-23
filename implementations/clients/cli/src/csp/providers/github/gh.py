"""GitHub operations via the ``gh`` CLI subprocess.

A generic wrapper around the ``gh`` command. Commands and other services call
these functions instead of invoking ``subprocess`` directly.
"""

from __future__ import annotations

import os
import subprocess
from http import HTTPStatus
from pathlib import Path

import yaml
from csp_backend_github.errors import GitHubReason, detail, forbidden_reason, http_status
from csp_sdk.errors import PermissionDeniedError, UnauthenticatedError, UnavailableError

from csp.providers.github.github_urls import gh_env
from csp.store_uri import GITHUB_HOST


def _gh_config_dir() -> Path:
    """Return the directory ``gh`` reads its own config from.

    Mirrors ``gh``'s own resolution order (``GH_CONFIG_DIR`` env var, else
    ``XDG_CONFIG_HOME/gh``, else ``~/.config/gh``) so :func:`configured_hosts`
    finds the same ``hosts.yml`` the ``gh`` CLI itself uses.
    """
    if gh_config_dir := os.environ.get("GH_CONFIG_DIR"):
        return Path(gh_config_dir)
    if xdg_config_home := os.environ.get("XDG_CONFIG_HOME"):
        return Path(xdg_config_home) / "gh"
    return Path.home() / ".config" / "gh"


def configured_hosts() -> list[str]:
    """Return every GitHub host ``gh`` is authenticated against, github.com first.

    Reads ``gh``'s own ``hosts.yml`` (rather than shelling out) so a multi-host
    setup -- github.com plus one or more GitHub Enterprise instances -- is
    fully enumerated instead of reflecting only whichever host happens to be
    ambient (``GH_HOST``/gh's own default). Falls back to ``["github.com"]``
    when the file is absent, empty, or unreadable.
    """
    try:
        raw = (_gh_config_dir() / "hosts.yml").read_text()
    except OSError:
        return [GITHUB_HOST]
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        return [GITHUB_HOST]
    if not isinstance(data, dict) or not data:
        return [GITHUB_HOST]
    hosts = sorted(data.keys())
    if GITHUB_HOST in hosts:
        hosts.remove(GITHUB_HOST)
        hosts.insert(0, GITHUB_HOST)
    return hosts


def gh_run(args: list[str], *, host: str | None = None, timeout: float | None = None) -> bytes | None:
    """Run a ``gh`` command and return raw stdout bytes, or ``None`` on failure.

    *timeout* is in seconds; ``None`` waits indefinitely. A command that runs
    past it is killed and counts as a failure.
    """
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, env=gh_env(host), timeout=timeout)  # noqa: S603
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def published_release_tags(slug: str, *, host: str | None = None, timeout: float | None = None) -> list[str] | None:
    """List published stable release tags, or return None if GitHub is unavailable or *timeout* expires."""
    out = gh_run(
        [
            "gh",
            "api",
            f"repos/{slug}/releases?per_page=100",
            "--paginate",
            "--jq",
            ".[] | select((.draft or .prerelease) | not) | .tag_name",
        ],
        host=host,
        timeout=timeout,
    )
    return out.decode().splitlines() if out is not None else None


def get_username(host: str | None = None) -> str:
    """Return the authenticated GitHub username for *host* (github.com by default)."""
    try:
        out = subprocess.check_output(  # noqa: S603
            ["gh", "api", "user", "-q", ".login"],  # noqa: S607
            stderr=subprocess.PIPE,
            env=gh_env(host),
        )
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or b"").decode(errors="replace")
        status = http_status(stderr)
        if exc.returncode == 4 or status == HTTPStatus.UNAUTHORIZED:
            reason = GitHubReason.CREDENTIAL_UNAVAILABLE if exc.returncode == 4 else GitHubReason.CREDENTIAL_REJECTED
            backend = detail(reason, httpStatus=status) if status is not None else detail(reason)
            raise UnauthenticatedError("No authenticated GitHub account is available", backend=backend) from exc
        reason = forbidden_reason(stderr) if status == HTTPStatus.FORBIDDEN else None
        if status == HTTPStatus.FORBIDDEN and reason != GitHubReason.RATE_LIMITED:
            raise PermissionDeniedError(
                "GitHub account lookup was denied", backend=detail(reason or GitHubReason.HTTP_ERROR, httpStatus=status)
            ) from exc
        reason = reason or (
            GitHubReason.RATE_LIMITED if status == HTTPStatus.TOO_MANY_REQUESTS else GitHubReason.HTTP_ERROR
        )
        backend = detail(reason, httpStatus=status) if status is not None else detail(GitHubReason.REQUEST_FAILED)
        raise UnavailableError("GitHub account lookup is unavailable", backend=backend) from exc
    try:
        login = out.decode().strip()
    except UnicodeError as exc:
        raise UnavailableError(
            "GitHub returned an invalid account response", backend=detail(GitHubReason.INVALID_RESPONSE)
        ) from exc
    if not login:
        raise UnavailableError(
            "GitHub returned an empty account response", backend=detail(GitHubReason.INVALID_RESPONSE)
        )
    return login
