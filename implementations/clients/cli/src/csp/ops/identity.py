"""Pure identity-resolution cores.

These functions take explicit data (parsed URIs, the authenticated login, the
configured map) and decide. They never touch a workspace, network, or clock;
the ws reads and the ``gh`` call live in ``csp.workspace.identity``, which feeds
the results here.
"""

from __future__ import annotations

from collections.abc import Iterable

from csp_sdk.model import UserUri
from csp_sdk.model.identity import StoreUri

from csp.store_uri import GITHUB_HOST, store_host


def identity_host(destination_uris: Iterable[StoreUri | None]) -> str:
    """Return the host the local identity lives on.

    github.com unless a destination is on a GitHub Enterprise host, in which
    case that host wins (the user's CSP identity belongs to the same host as the
    destinations they use).
    """
    for uri in destination_uris:
        if uri is not None and store_host(uri) != GITHUB_HOST:
            return store_host(uri)
    return GITHUB_HOST


def verify_gh_access(authed_login: str | None, uri: UserUri) -> str | None:
    """Return a warning if *authed_login* can't act as *uri*'s login, else ``None``."""
    host, login = uri.host, uri.username
    if authed_login is None:
        return (
            f"gh is not authenticated to {host}, so this identity can't be verified. "
            f"Run: gh auth login --hostname {host}"
        )
    if login and authed_login.lower() != login.lower():
        return (
            f"gh on {host} is authenticated as {authed_login!r}, not {login!r}. "
            f"The identity was saved anyway; switch accounts with `gh auth switch` if this is wrong."
        )
    return None


def identity_error_message(host: str) -> str:
    """Return an actionable error telling the user how to set their identity."""
    if host == GITHUB_HOST:
        return (
            "Could not resolve your CSP user id: `gh api user` failed.\n\n"
            "Authenticate with GitHub, then retry:\n"
            "    gh auth login\n\n"
            "Or set your identity explicitly (persisted to ~/.csp/vault/config/config.yml):\n"
            "    csp config set-user-id github.com/<your-login>\n\n"
            "Or for a one-off: export CSP_USER_URI=github.com/<your-login>"
        )
    return (
        f"Could not resolve your CSP user id on {host}: `gh api user` failed.\n\n"
        f"This store is hosted on GitHub Enterprise ({host}). Either authenticate "
        f"gh to that host:\n"
        f"    gh auth login --hostname {host}\n\n"
        f"Or set your identity explicitly using the canonical host/username form (which records "
        f"the host):\n"
        f"    csp config set-user-id {host}/<your-login>\n\n"
        f"Or for a one-off: export CSP_USER_URI={host}/<your-login>"
    )
