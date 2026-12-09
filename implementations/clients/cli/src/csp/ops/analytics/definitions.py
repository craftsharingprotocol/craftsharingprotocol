"""Event definitions, storage placement, and telemetry dimensions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from csp.formats.events import EVENT_ID_PATTERN, EventName

EVENT_ID_RE = re.compile(EVENT_ID_PATTERN)


def new_event_id() -> str:
    return f"evt_{uuid4().hex}"


class Tally(Protocol):
    def seed(self) -> dict[str, int]: ...
    def add(self, bucket: dict[str, int], attributes: Mapping[str, object]) -> None: ...
    def properties(self, bucket: Mapping[str, int]) -> dict[str, int]: ...


class SuccessFailureTally:
    def seed(self) -> dict[str, int]:
        return {"success": 0, "failure": 0}

    def add(self, bucket: dict[str, int], attributes: Mapping[str, object]) -> None:
        bucket["success" if attributes["csp.operation.success"] else "failure"] += 1

    def properties(self, bucket: Mapping[str, int]) -> dict[str, int]:
        return {"success_count": bucket["success"], "failure_count": bucket["failure"]}


class CountTally:
    def seed(self) -> dict[str, int]:
        return {"count": 0}

    def add(self, bucket: dict[str, int], attributes: Mapping[str, object]) -> None:
        bucket["count"] += 1

    def properties(self, bucket: Mapping[str, int]) -> dict[str, int]:
        return {"count": bucket["count"]}


def bounded_agent_host(value: object) -> str:
    if not value:
        return "unknown"
    name = str(value).strip().casefold()
    return name if name in {"claude", "claude-code", "codex", "devin"} else "other"


@dataclass(frozen=True)
class EventDefinition:
    event_name: EventName
    dimensions: tuple[str, ...]
    tally: Tally
    reject_on: str | None = None

    def dimension_key(self, attributes: Mapping[str, object]) -> tuple[str, ...]:
        values = []
        for name in self.dimensions:
            value = attributes.get(name)
            if name == "csp.agent_host.name" and self.event_name != "csp.error.captured":
                value = bounded_agent_host(value)
            elif name == "csp.telemetry.environment":
                value = value or "production"
            values.append(str(value or "unknown"))
        return tuple(values)

    def dimension_properties(self, key: tuple[str, ...]) -> dict[str, str]:
        return dict(zip(self.dimensions, key, strict=True))


_DEFINITIONS = (
    EventDefinition(
        "csp.error.captured",
        (
            "csp.operation.name",
            "csp.client.name",
            "csp.client.version",
            "csp.agent_host.name",
            "csp.agent_host.version",
            "csp.error.fingerprint",
            "csp.telemetry.environment",
        ),
        CountTally(),
    ),
    EventDefinition(
        "csp.operation.completed",
        ("csp.operation.name", "csp.client.name", "csp.agent_host.name", "csp.telemetry.environment"),
        SuccessFailureTally(),
        "csp.operation.name",
    ),
    EventDefinition(
        "csp.skill.read",
        ("gen_ai.skill.name", "gen_ai.skill.resource.name", "csp.agent_host.name", "csp.telemetry.environment"),
        CountTally(),
    ),
    EventDefinition(
        "csp.craft.loaded",
        ("csp.craft.id", "csp.client.name", "csp.agent_host.name", "csp.telemetry.environment"),
        CountTally(),
    ),
)
_BY_EVENT_NAME: dict[str, EventDefinition] = {definition.event_name: definition for definition in _DEFINITIONS}


def resolve_event_definition(event_name: str) -> EventDefinition:
    try:
        return _BY_EVENT_NAME[event_name]
    except KeyError as exc:
        raise ValueError(f"unknown event name {event_name!r}; expected one of {', '.join(_BY_EVENT_NAME)}") from exc


def all_event_definitions() -> tuple[EventDefinition, ...]:
    return _DEFINITIONS
