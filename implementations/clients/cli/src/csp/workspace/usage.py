"""Craft usage statistics: the workspace ``Usage`` domain object plus the
workspace-facing loaders over the pure ``ops.usage`` cores."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from csp.ops.usage import (
    LocalUsageSummary,
    UsageAggregate,
    UsageEntry,
    UsageReport,
    aggregate_usage,
    rank_usage,
    summarize_usage,
)

if TYPE_CHECKING:
    from csp.workspace.workspace import Workspace

__all__ = [
    "Usage",
    "UsageAggregate",
    "UsageEntry",
    "UsageReport",
]

_log = logging.getLogger(__name__)


class Usage:
    """Craft-load reports over recorded workspace analytics.

    Exposed as ``Workspace.usage``. Reads ``csp.craft.loaded.jsonl`` and delegates aggregation to ``ops.usage``.
    """

    def __init__(self, workspace: Workspace) -> None:
        self._ws = workspace

    def load(self) -> dict[str, UsageAggregate]:
        """Aggregated usage keyed by craft ID."""
        try:
            return aggregate_usage(self._ws.events.load("csp.craft.loaded"))
        except OSError:
            _log.debug("could not load craft usage", exc_info=True)
            return {}

    def stats(self) -> list[UsageEntry]:
        """Craft deliveries ranked by load count across revisions and locations."""
        return rank_usage(self.load())

    def summary(self) -> LocalUsageSummary:
        return summarize_usage(self.load())

    def report(self, limit: int) -> UsageReport:
        """Totals over every craft and the ``limit`` most used crafts."""
        raw = self.load()
        return UsageReport(local=summarize_usage(raw), crafts=rank_usage(raw)[:limit])
