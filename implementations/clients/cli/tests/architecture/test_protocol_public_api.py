"""Tests for the public csp.protocol and csp.workflow APIs."""

from __future__ import annotations


def test_retired_profile_models_are_unavailable() -> None:
    import csp.formats as formats

    assert not hasattr(formats, "ProfileDef")
    assert not hasattr(formats, "ProfileMetadataDef")
