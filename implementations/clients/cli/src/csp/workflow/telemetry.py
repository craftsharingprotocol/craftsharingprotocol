"""Send completed-day analytics and acknowledge confirmed delivery."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from csp.formats.events import PendingTelemetryDelivery
from csp.ops.analytics.aggregation import aggregate
from csp.ops.analytics.definitions import all_event_definitions
from csp.providers.posthog import build_batch_payload, build_posthog_event, send_posthog

if TYPE_CHECKING:
    from csp.workspace.events import Events
    from csp.workspace.workspace import Workspace

log = logging.getLogger(__name__)


class SendReport(BaseModel):
    """Outcome of a telemetry delivery or preview."""

    error: str | None = None
    events_sent: int = 0
    dry_run: bool = False
    telemetry_enabled: bool = True
    by_event_name: dict[str, int] = Field(default_factory=dict)
    batch: dict[str, Any] | None = None


class TelemetryStatus(BaseModel):
    enabled: bool
    setting_source: str
    notice_current: bool
    pending_events: int


def telemetry_notice_seen(ws: Workspace) -> bool:
    """Whether the user has chosen against the current telemetry notice."""
    from csp.workspace.analytics_enablement import notice_current

    try:
        return ws.config_fs_provider().exists() and notice_current(ws.config_fs_provider().load().telemetry)
    except (OSError, ValueError):
        return False


def telemetry_status(ws: Workspace, environ: Mapping[str, str] | None = None) -> TelemetryStatus:
    import os

    env = environ if environ is not None else os.environ
    events = ws.events_for(env)
    if env.get("CSP_TELEMETRY"):
        source = "CSP_TELEMETRY"
    else:
        source = "config.yml" if ws.config_fs_provider().exists() else "default"
    return TelemetryStatus(
        enabled=events.telemetry_enabled(),
        setting_source=source,
        notice_current=telemetry_notice_seen(ws),
        pending_events=events.pending_event_count(),
    )


def send_telemetry(
    ws: Workspace,
    environ: Mapping[str, str] | None = None,
    *,
    send: Callable[[dict[str, Any]], None] | None = None,
    dry_run: bool = False,
) -> SendReport:
    """Send or preview the next completed-day telemetry batch.

    Never raises. A telemetry fault must not fail louder than the action that
    triggered it, so storage and network errors resolve to a report rather than
    an exception.
    """
    try:
        return _send(ws, environ, send=send, dry_run=dry_run)
    except (OSError, TypeError, ValueError) as exc:
        log.debug("send-telemetry failed", exc_info=True)
        return SendReport(error=str(exc), dry_run=dry_run)


def _send(
    ws: Workspace,
    environ: Mapping[str, str] | None,
    *,
    send: Callable[[dict[str, Any]], None] | None,
    dry_run: bool,
) -> SendReport:
    import os

    env = environ if environ is not None else os.environ
    events = ws.events_for(env)

    with events.send_lock() as acquired:
        if not acquired:
            # Another send is already mid read-through-drain for this
            # workspace. Bail rather than wait: this run's would-be rollup
            # either gets covered by the run holding the lock, or is picked
            # up again at the next delivery attempt. See Events.send_lock.
            log.debug("send-telemetry already in progress for this workspace; skipping")
            return SendReport(
                error="Telemetry delivery is in progress; retry preview." if dry_run else None,
                dry_run=dry_run,
            )

        with events.consent_lock():
            if not events.telemetry_enabled():
                if not dry_run:
                    events.discard_queue()
                return SendReport(telemetry_enabled=False, dry_run=dry_run)

        saved = events.pending_delivery()
        delivery = saved or _prepare_delivery(events, today=ws.clock.today().isoformat())
        built = delivery.batch["batch"]
        report = SendReport(
            events_sent=len(built),
            dry_run=dry_run,
            by_event_name=dict(Counter(event["event"] for event in built)),
        )

        if dry_run:
            report.batch = delivery.batch if built else None
            return report

        with events.consent_lock():
            if not events.telemetry_enabled():
                events.discard_queue()
                return SendReport(telemetry_enabled=False)
            if built and saved is None:
                events.save_delivery(delivery)

        if built:
            (send or send_posthog)(delivery.batch)
        if delivery.event_ids:
            events.acknowledge_delivery(delivery.event_ids)

        return report


def _prepare_delivery(events: Events, *, today: str) -> PendingTelemetryDelivery:
    pending = events.pending(today=today)
    built: list[dict[str, Any]] = []
    for spec in all_event_definitions():
        event_ids = pending.get(spec.event_name) or []
        if not event_ids:
            continue
        built.extend(
            build_posthog_event(
                event_name=spec.event_name,
                analytics_id=daily.analytics_id,
                date=daily.date,
                dimensions=spec.dimension_properties(daily.dimension_key),
                counts=spec.tally.properties(daily.counts),
                event_ids=daily.event_ids,
                error_report=daily.example.attributes.error_report if daily.example else None,
            )
            for daily in aggregate(spec, events.records_for(spec, event_ids))
        )
    return PendingTelemetryDelivery(
        event_ids=[event_id for ids in pending.values() for event_id in ids],
        batch=build_batch_payload(built),
    )
