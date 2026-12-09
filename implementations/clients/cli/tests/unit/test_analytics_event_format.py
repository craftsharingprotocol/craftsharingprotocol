"""Local analytics contract boundaries and optional caller attribution."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from csp.formats.events import AnalyticsEvent, EventAttributes

CRAFT_ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
CRAFT_URI = f"csp+file:///crafts#{CRAFT_ID}@sha256:{'a' * 64}"


def record(**changes: object) -> dict:
    return {
        "schema_version": 4,
        "event_id": "evt_0123456789abcdef0123456789abcdef",
        "timestamp": "2026-11-07T15:30:00.000Z",
        "event_name": "csp.craft.loaded",
        "attributes": {"csp.craft.uri": CRAFT_URI, "csp.craft.id": CRAFT_ID},
        **changes,
    }


@pytest.mark.parametrize("client", ["cli", "mcp", "plugin", "sdk", "api", None])
def test_load_does_not_require_agent_or_conversation(client: str | None) -> None:
    data = record()
    if client:
        data["attributes"]["csp.client.name"] = client
    event = AnalyticsEvent.parse(data)
    assert event.model_dump(by_alias=True, exclude_none=True) == data


def test_observed_attribution_round_trips_as_plain_values() -> None:
    data = record()
    data["attributes"].update(
        {
            "csp.client.name": "mcp",
            "csp.client.version": "0.1.0",
            "csp.agent_host.name": "claude-code",
            "csp.agent_host.version": "1.2.3",
            "gen_ai.agent.name": "csp:extract-agent",
            "gen_ai.agent.version": "2026-11-08",
            "gen_ai.conversation.id": "actual-conversation-id",
            "enduser.pseudo.id": "analytics_0123456789abcdef0123456789abcdef",
        }
    )
    assert AnalyticsEvent.parse(data).model_dump(by_alias=True, exclude_none=True) == data


@pytest.mark.parametrize(
    "changes",
    [
        {"event_id": "legacy"},
        {"timestamp": "2026-11-07T15:30:00"},
        {"timestamp": "2026-02-30T15:30:00.000Z"},
        {"schema_version": 3},
        {"schema_version": 5},
        {"event_name": "unknown"},
        {"argv": "private content"},
    ],
)
def test_invalid_envelopes_are_rejected(changes: dict) -> None:
    with pytest.raises(ValueError):
        AnalyticsEvent.parse(record(**changes))


@pytest.mark.parametrize(
    "attributes",
    [
        {"csp.craft.uri": CRAFT_URI},
        {"csp.craft.uri": "broken", "csp.craft.id": CRAFT_ID},
        {"csp.craft.uri": CRAFT_URI.split("@")[0], "csp.craft.id": CRAFT_ID},
        {"csp.craft.uri": CRAFT_URI, "csp.craft.id": "craft_other"},
        {"csp.craft.uri": CRAFT_URI, "csp.craft.id": CRAFT_ID, "csp.operation.name": "status"},
        {"csp.craft.uri": CRAFT_URI, "csp.craft.id": CRAFT_ID, "prompt": "private content"},
        {"csp.craft.uri": CRAFT_URI, "csp.craft.id": CRAFT_ID, "enduser.pseudo.id": "github.com/alice"},
    ],
)
def test_invalid_load_attributes_are_rejected(attributes: dict) -> None:
    with pytest.raises(ValidationError):
        AnalyticsEvent.parse(record(attributes=attributes))


def test_failed_operations_are_valid_events() -> None:
    event = AnalyticsEvent.parse(
        record(
            event_name="csp.operation.completed",
            attributes={"csp.client.name": "cli", "csp.operation.name": "craft show", "csp.operation.success": False},
        )
    )
    assert event.attributes.operation_success is False


def test_operation_success_requires_a_boolean() -> None:
    with pytest.raises(ValidationError):
        EventAttributes(operation_name="status", operation_success="true")
