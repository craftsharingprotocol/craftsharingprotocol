"""Local analytics records and validated caller attribution.

Export dimensions are selected separately in the analytics event definitions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, ClassVar, Generic, Literal, cast

from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from typing_extensions import Self, TypeVar

from csp.analytics_identity import AnalyticsId
from csp.formats.error_report import ErrorReport
from csp.formats.versioned import VersionedModel

EVENT_SCHEMA_VERSION = 4
EVENT_ID_PATTERN = "^evt_[0-9a-f]{32}$"
EventName = Literal["csp.craft.loaded", "csp.operation.completed", "csp.skill.read", "csp.error.captured"]
ClientName = Literal["cli", "mcp", "plugin", "sdk", "api"]


class PendingTelemetryDelivery(BaseModel):
    """Exact HTTP batch and queue entries retained until delivery is confirmed."""

    model_config = ConfigDict(extra="forbid")
    event_ids: list[str]
    batch: dict[str, Any]

    @field_validator("batch")
    @classmethod
    def valid_batch(cls, value: dict[str, Any]) -> dict[str, Any]:
        events = value.get("batch")
        if (
            not isinstance(value.get("api_key"), str)
            or not isinstance(events, list)
            or any(not isinstance(event, dict) or not isinstance(event.get("event"), str) for event in events)
        ):
            raise ValueError("Invalid pending telemetry batch; expected api_key and named events")
        return value


class CallerContext(BaseModel):
    """Observed attribution supplied by an application adapter."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", frozen=True)
    client_name: Annotated[ClientName | None, Field(alias="csp.client.name")] = None
    client_version: Annotated[str | None, Field(alias="csp.client.version", min_length=1, max_length=120)] = None
    agent_host_name: Annotated[str | None, Field(alias="csp.agent_host.name", min_length=1, max_length=120)] = None
    agent_host_version: Annotated[str | None, Field(alias="csp.agent_host.version", min_length=1, max_length=120)] = (
        None
    )
    agent_name: Annotated[str | None, Field(alias="gen_ai.agent.name", min_length=1, max_length=120)] = None
    agent_version: Annotated[str | None, Field(alias="gen_ai.agent.version", min_length=1, max_length=120)] = None
    conversation_id: Annotated[str | None, Field(alias="gen_ai.conversation.id", min_length=1, max_length=120)] = None


class EventAttribution(CallerContext):
    """Attribution common to all persisted event subjects."""

    analytics_id: Annotated[AnalyticsId | None, Field(alias="enduser.pseudo.id")] = None
    telemetry_environment: Annotated[
        Literal["production", "development", "test"] | None, Field(alias="csp.telemetry.environment")
    ] = None


class EventAttributes(EventAttribution):
    """Typed attributes shared by local analytics event streams."""

    craft_uri: Annotated[str | None, Field(alias="csp.craft.uri")] = None
    craft_id: Annotated[str | None, Field(alias="csp.craft.id")] = None
    operation_name: Annotated[str | None, Field(alias="csp.operation.name", min_length=1, max_length=120)] = None
    operation_success: Annotated[StrictBool | None, Field(alias="csp.operation.success")] = None
    error_fingerprint: Annotated[str | None, Field(alias="csp.error.fingerprint", pattern=r"^[0-9a-f]{64}$")] = None
    error_report: Annotated[ErrorReport | None, Field(alias="csp.error.report")] = None
    skill_name: Annotated[str | None, Field(alias="gen_ai.skill.name", min_length=1, max_length=200)] = None

    skill_resource_name: Annotated[
        str | None, Field(alias="gen_ai.skill.resource.name", min_length=1, max_length=200)
    ] = None

    @field_validator("skill_resource_name")
    @classmethod
    def relative_skill_resource(cls, value: str | None) -> str | None:
        if value is not None and ("\\" in value or any(part in {"", ".", ".."} for part in value.split("/"))):
            raise ValueError("skill resource name must be a skill-relative path")
        return value


_AttributesT = TypeVar("_AttributesT", bound=EventAttribution, default=EventAttributes, covariant=True)


class AnalyticsEvent(VersionedModel, Generic[_AttributesT]):
    """One local JSONL record with explicit event semantics and optional attribution."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", frozen=True)
    schema_version: Annotated[Literal[4], Field(alias="schema_version")] = EVENT_SCHEMA_VERSION
    _CURRENT_VERSION: ClassVar[int] = EVENT_SCHEMA_VERSION
    _MIGRATIONS_FROM_VERSION: ClassVar[dict] = {}
    event_id: str = Field(
        pattern=EVENT_ID_PATTERN, description="Identity of this occurrence, preserved across retries."
    )
    timestamp: str = Field(
        pattern="^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}\\.\\d{3}Z$",
        description="UTC event time in RFC 3339 format with millisecond precision.",
    )
    event_name: EventName
    attributes: _AttributesT

    @field_validator("timestamp")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        return value

    @model_validator(mode="after")
    def event_attributes(self) -> Self:
        attributes = self.attributes
        subjects = {
            name
            for name in (
                "craft_uri",
                "craft_id",
                "operation_name",
                "operation_success",
                "skill_name",
                "skill_resource_name",
                "error_fingerprint",
                "error_report",
            )
            if getattr(attributes, name, None) is not None
        }
        required = {
            "csp.craft.loaded": {"craft_uri", "craft_id"},
            "csp.operation.completed": {"operation_name", "operation_success"},
            "csp.skill.read": {"skill_name", "skill_resource_name"},
            "csp.error.captured": {"operation_name", "error_fingerprint", "error_report"},
        }[self.event_name]
        if subjects != required:
            raise ValueError(
                f"{self.event_name} requires exactly these subject attributes: {', '.join(sorted(required))}"
            )
        if self.event_name == "csp.craft.loaded":
            try:
                uri = CraftUri.parse(cast(str, getattr(attributes, "craft_uri")))
            except InvalidDataError as exc:
                raise ValueError(str(exc)) from exc
            if uri.digest is None:
                raise ValueError("craft load requires an exact revision URI")
            if uri.id != getattr(attributes, "craft_id"):
                raise ValueError("craft ID must match the revision URI")
        return self
