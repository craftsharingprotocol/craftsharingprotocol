"""GitHub repository URLs and host selection for subprocesses."""

from __future__ import annotations

import os

from csp.store_uri import GITHUB_HOST


def parse_repo_url(url: str) -> tuple[str, str] | None:
    """Split an ``https://<host>/<owner>/<repo>`` URL into ``(host, "owner/repo")``.

    Returns ``None`` when *url* doesn't have exactly a host, owner, and repo
    segment (e.g. empty, or missing the owner/repo path).
    """
    stripped = url.removeprefix("https://").removeprefix("http://").rstrip("/")
    parts = stripped.split("/")
    if len(parts) != 3 or not all(parts):
        return None
    host, owner, repo = parts
    return host, f"{owner}/{repo}"


def gh_env(host: str | None) -> dict[str, str] | None:
    """Return a subprocess env that points ``gh`` at *host*, or ``None`` for the default.

    ``gh`` honours ``GH_HOST`` for every subcommand (``api``, ``repo``, ``pr``,
    ``search``, ...), so setting it is the uniform way to target a GitHub
    Enterprise host. Returns ``None`` when *host* is absent or github.com (gh's
    built-in default) so callers can pass ``env=gh_env(host)`` unconditionally
    without copying the environment in the common case.
    """
    if not host or host == GITHUB_HOST:
        return None
    env = os.environ.copy()
    env["GH_HOST"] = host
    return env
