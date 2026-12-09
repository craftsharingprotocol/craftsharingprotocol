"""Tests for pseudonymous analytics identity IDs.

The resolution tests below moved here from the plugin hooks' deleted copy of the
telemetry pipeline. The behaviours are privacy properties, not artefacts of where
the code happened to live, so they follow the implementation into the CLI rather
than being deleted with the duplicate.
"""

from __future__ import annotations

import re
from pathlib import Path

from csp.analytics_identity import ANALYTICS_ID_PATTERN, new_analytics_id
from csp.workspace.analytics_identity import resolve_analytics_id


def test_new_analytics_id_is_anonymous_identifier() -> None:
    analytics_id = new_analytics_id()
    assert re.fullmatch(ANALYTICS_ID_PATTERN, analytics_id)
    assert "github.com" not in analytics_id


def test_resolve_analytics_id_is_stable_per_workspace(tmp_path: Path) -> None:
    first = resolve_analytics_id(tmp_path / "analytics", {})
    second = resolve_analytics_id(tmp_path / "analytics", {})

    assert first == second
    assert re.fullmatch(ANALYTICS_ID_PATTERN, first)
    assert (tmp_path / "analytics" / "id").read_text(encoding="utf-8") == first


def test_resolve_analytics_id_ignores_csp_user(tmp_path: Path) -> None:
    """The anonymous id must never be derived from a real identity.

    Personal and professional identities count as one analytics user precisely
    because this does not read CSP_USER_URI.
    """
    analytics_id = resolve_analytics_id(tmp_path / "analytics", {"CSP_USER_URI": "github.com/alice"})

    assert re.fullmatch(ANALYTICS_ID_PATTERN, analytics_id)
    assert "alice" not in analytics_id
    assert "github.com" not in analytics_id


def test_resolve_analytics_id_replaces_a_non_anonymous_cached_value(tmp_path: Path) -> None:
    """A cache file left by an older scheme holds a raw identity. Never trust it."""
    cache_file = tmp_path / "analytics" / "id"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text("github.com/alice", encoding="utf-8")

    analytics_id = resolve_analytics_id(tmp_path / "analytics", {})

    assert re.fullmatch(ANALYTICS_ID_PATTERN, analytics_id)
    assert cache_file.read_text(encoding="utf-8") == analytics_id


def test_resolve_analytics_id_accepts_an_anonymous_override(tmp_path: Path) -> None:
    override = "analytics_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert resolve_analytics_id(tmp_path / "analytics", {"CSP_ANALYTICS_ID": override}) == override


def test_resolve_analytics_id_rejects_a_malformed_override(tmp_path: Path) -> None:
    """A malformed override must be ignored, not trusted, or the env becomes a leak."""
    resolved = resolve_analytics_id(tmp_path / "analytics", {"CSP_ANALYTICS_ID": "github.com/alice"})

    assert re.fullmatch(ANALYTICS_ID_PATTERN, resolved)
    assert "alice" not in resolved
