"""Workspace preference format checks."""

import pytest
from csp_sdk.model.errors import InvalidDataError

from csp.formats.preferences import parse_preferences


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"count: 0", {"count": 0}),
        (b"enabled: false", {"enabled": False}),
        (b"region: east", {"region": "east"}),
        (b"{}", {}),
    ],
)
def test_resolved_preferences_accept_falsy_values_and_missing_keys(raw: bytes, expected: dict) -> None:
    """Unresolved declarations may be absent while zero and false remain resolved."""
    assert parse_preferences(raw, keys=("count", "enabled", "region", "missing")) == expected


@pytest.mark.parametrize("raw", [b"region: null", b'region: " "', b"unexpected: secret-value", b"invalid-key: east"])
def test_preferences_reject_unresolved_and_unknown_keys(raw: bytes) -> None:
    """Explain the violated rule without disclosing preference values."""
    with pytest.raises(InvalidDataError) as caught:
        parse_preferences(raw, keys=("region",))
    assert "secret-value" not in str(caught.value)


@pytest.mark.parametrize(
    "raw",
    [b"region: first\nregion: secret-value", b"region: [secret-value", b"region: &value secret-value", b"[]", b"\xff"],
)
def test_preferences_reject_ambiguous_or_malformed_yaml(raw: bytes) -> None:
    """Strict YAML loading does not echo resolved values in parser diagnostics."""
    with pytest.raises(InvalidDataError) as caught:
        parse_preferences(raw)
    assert "secret-value" not in str(caught.value)
