"""Audience scopes and omission semantics across the wire boundary."""

from dataclasses import replace

import pytest
from helpers import RPC_STORE, RpcResolution
from pydantic import ValidationError

from csp_sdk.backend import StoreAudience, validate_audience
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.rpc._results import RESOLVE, resolve
from csp_sdk.rpc.wire import decode_resolve


@pytest.mark.parametrize("scope", ["personal", "shared", "organization", "public"])
def test_audience_round_trip(scope: str) -> None:
    """Every supported scope survives resolution without recipient details."""
    original = replace(RpcResolution().resolve(RPC_STORE), store_audience=StoreAudience(scope=scope))
    wire = resolve(original)
    assert decode_resolve(wire) == original.store_metadata
    assert wire["store"]["audience"] == {"scope": scope}
    assert validate_audience(wire["store"]["audience"]) == original.store_audience
    assert "visibility" not in wire
    assert "audience" not in wire


def test_unavailable_audience_is_omitted_instead_of_null() -> None:
    """Unavailable observations use omission consistently across wire validators."""
    original = replace(RpcResolution().resolve(RPC_STORE), store_audience=None)
    wire = resolve(original)
    assert "audience" not in wire["store"]
    assert decode_resolve(wire) == original.store_metadata
    wire["store"]["audience"] = None
    with pytest.raises(InvalidDataError):
        decode_resolve(wire)
    with pytest.raises(ValidationError):
        RESOLVE.validate_python(wire)


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"scope": "private"},
        {"scope": "group"},
        {"scope": "enterprise"},
        {"scope": None},
        {"scope": "personal", "readers": []},
        {"public": False, "complete": True},
    ],
)
def test_invalid_audience_is_rejected(value: dict) -> None:
    """Unknown scopes and legacy reader fields cannot enter the portable contract."""
    with pytest.raises(InvalidDataError):
        validate_audience(value)
