"""Set resolved preference values into a craft's ``preferences.yml``.

The provider stores values and confirmations under the selected Craft publication.
"""

from __future__ import annotations

import re

from csp_sdk.model import CraftUri, Preference
from csp_sdk.model.preferences import is_resolved_value

from csp.workflow.audit import fetch_audited_content
from csp.workspace import Workspace
from csp.workspace.providers.craft_state_fs import CraftStateFileSystemProvider

_SECRET_REQUEST = re.compile(
    r"password|passphrase|credential|secret|private[ _-]?key|api[ _-]?key|"
    r"(?:oauth2?|oidc|api|access|refresh|bearer|auth|session)[ _-]?tokens?|"
    r"(?<![a-z])jwt(?![a-z])|(?<![a-z])token(?![a-z]|[ _-]+(?:budget|count|limit)(?![a-z]))",
    re.IGNORECASE,
)


def requests_secret(key: str, acquire: str) -> bool:
    """Identify known credential requests in a preference declaration."""
    return _SECRET_REQUEST.search(f"{key} {acquire}") is not None


def set_preferences(
    provider: CraftStateFileSystemProvider,
    uri: CraftUri,
    preferences: list[Preference],
    updates: dict[str, str],
) -> tuple[list[str], list[str]]:
    """Merge *updates* into the craft's ``preferences.yml`` and rewrite it.

    Returns ``(resolved_keys, unresolved_keys)`` after the write, both sorted.

    Undeclared keys (not in *preferences*) raise ``ValueError``. An existing but
    malformed ``preferences.yml`` is treated as empty so this call repairs it,
    rather than propagating the parse error.
    """
    acquisitions = {p.key: p.acquire for p in preferences}
    undeclared = sorted(updates.keys() - acquisitions.keys())
    if undeclared:
        raise ValueError(f"undeclared preference keys: {', '.join(undeclared)}")
    allowed = {key: acquire for key, acquire in acquisitions.items() if not requests_secret(key, acquire)}
    forbidden = sorted(updates.keys() - allowed.keys())
    if forbidden:
        raise ValueError(f"preferences cannot hold credentials or secrets: {', '.join(forbidden)}")

    blank = sorted(k for k, v in updates.items() if not is_resolved_value(v))
    if blank:
        raise ValueError(f"preference values cannot be empty: {', '.join(blank)}")

    resolved = provider.write_preferences(uri, updates, confirmed=allowed)
    return sorted(resolved), sorted(acquisitions.keys() - resolved)


def set_craft_preferences(ws: Workspace, uri: CraftUri, updates: dict[str, str]) -> tuple[list[str], list[str]]:
    craft = fetch_audited_content(ws, uri)
    preferences = [
        Preference.model_validate(value) for value in craft.revision.metadata.document().get("preferences", [])
    ]
    return set_preferences(ws.vault.craft_state_fs_provider(), craft.canonical_uri, preferences, updates)
