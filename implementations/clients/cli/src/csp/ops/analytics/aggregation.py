"""Daily analytics totals grouped by recorded identity and dimensions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from csp.formats.events import AnalyticsEvent
from csp.ops.analytics.definitions import EventDefinition
from csp.ops.analytics.errors import report_quality

Bucket = Mapping[str, int]
DimensionKey = tuple[str, ...]


@dataclass(frozen=True)
class DailyAggregate:
    date: str
    analytics_id: str
    dimension_key: DimensionKey
    counts: Bucket
    event_ids: tuple[str, ...]
    example: AnalyticsEvent | None = None


def aggregate(definition: EventDefinition, records: Sequence[AnalyticsEvent]) -> list[DailyAggregate]:
    """Group identified occurrences by UTC date, recorded identity and dimensions."""
    buckets: dict[tuple[str, str, DimensionKey], list[AnalyticsEvent]] = {}
    for record in records:
        analytics_id = record.attributes.analytics_id
        if analytics_id is None:
            continue
        attributes = record.attributes.model_dump(by_alias=True, exclude_none=True)
        key = (record.timestamp[:10], analytics_id, definition.dimension_key(attributes))
        buckets.setdefault(key, []).append(record)
    result = []
    for key, group in sorted(buckets.items()):
        counts = definition.tally.seed()
        for record in group:
            definition.tally.add(counts, record.attributes.model_dump(by_alias=True, exclude_none=True))
        example = min(group, key=_example_order) if definition.event_name == "csp.error.captured" else None
        result.append(DailyAggregate(*key, counts, tuple(sorted(record.event_id for record in group)), example))
    return result


def _example_order(record: AnalyticsEvent) -> tuple:
    report = record.attributes.error_report
    assert report is not None
    return (*(not value for value in report_quality(report)), record.timestamp, record.event_id)
