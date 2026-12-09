"""Aggregate and rank recorded craft usage."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from csp.formats.events import AnalyticsEvent


@dataclass
class UsageAggregate:
    """Internal-only accumulator used during aggregation in aggregate_usage.

    Not a result type; never passed to a renderer or serialized.
    Uses a mutable set for session_ids to support incremental updates.
    """

    reads: int = 0
    session_ids: set[str] = field(default_factory=set)
    last: str = ""
    craft_uri: str | None = None


class UsageEntry(BaseModel):
    craft_id: str
    craft_uri: str
    loads: int = Field(ge=0)
    conversations: int = Field(ge=0)
    last_loaded_at: str


class LocalUsageSummary(BaseModel):
    loads: int = Field(ge=0)
    crafts: int = Field(ge=0)
    conversations: int = Field(ge=0)
    last_loaded_at: str | None = None


class UsageReport(BaseModel):
    """Local totals and the most used crafts, most used first."""

    local: LocalUsageSummary
    crafts: list[UsageEntry] = Field(default_factory=list)


def summarize_usage(raw: dict[str, UsageAggregate]) -> LocalUsageSummary:
    conversations = {session for data in raw.values() for session in data.session_ids}
    return LocalUsageSummary(
        loads=sum(data.reads for data in raw.values()),
        crafts=len(raw),
        conversations=len(conversations),
        last_loaded_at=max((data.last for data in raw.values()), default=None),
    )


def aggregate_usage(records: Iterable[AnalyticsEvent]) -> dict[str, UsageAggregate]:
    """Group revisions and locations by stable craft identity."""
    crafts: dict[str, UsageAggregate] = defaultdict(UsageAggregate)
    for record in records:
        if record.event_name != "csp.craft.loaded" or record.attributes.craft_id is None:
            continue
        data = crafts[record.attributes.craft_id]
        data.reads += 1
        if record.attributes.conversation_id:
            data.session_ids.add(record.attributes.conversation_id)
        if record.timestamp > data.last:
            data.last = record.timestamp
            data.craft_uri = record.attributes.craft_uri
    return dict(crafts)


def rank_usage(raw: dict[str, UsageAggregate]) -> list[UsageEntry]:
    """Rank stable craft identities by loads and show their latest pinned URI."""
    ranked = sorted(raw.items(), key=lambda item: (-item[1].reads, item[0]))
    return [
        UsageEntry(
            craft_id=identity,
            craft_uri=data.craft_uri or "",
            loads=data.reads,
            conversations=len(data.session_ids),
            last_loaded_at=data.last,
        )
        for identity, data in ranked
    ]
