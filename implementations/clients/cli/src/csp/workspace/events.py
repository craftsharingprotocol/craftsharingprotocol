"""Record local analytics and queue events when telemetry is enabled."""

from __future__ import annotations

import fcntl
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import timezone
from pathlib import Path
from typing import TYPE_CHECKING

from csp.formats.events import AnalyticsEvent, CallerContext, EventAttributes, PendingTelemetryDelivery
from csp.ops.analytics.definitions import EventDefinition, new_event_id, resolve_event_definition
from csp.ops.analytics.reject import is_rejected
from csp.workspace.analytics_enablement import telemetry_enabled
from csp.workspace.analytics_identity import resolve_analytics_id
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider

if TYPE_CHECKING:
    from csp_sdk.model.identity import CraftUri

    from csp.workspace.workspace import Workspace

log = logging.getLogger(__name__)


class Events:
    """Own event persistence, pseudonymous identity, and telemetry eligibility."""

    def __init__(self, ws: Workspace, environ: Mapping[str, str] | None = None) -> None:
        self._ws = ws
        if environ is None:
            import os

            environ = os.environ
        self._environ = environ

    def record_craft_load(self, uri: CraftUri, *, context: CallerContext | None = None) -> str | None:
        try:
            return self.record(
                "csp.craft.loaded",
                attributes=EventAttributes.model_validate(
                    {
                        **(context.model_dump(exclude_none=True) if context else {}),
                        "craft_uri": str(uri),
                        "craft_id": uri.id,
                    }
                ),
            )
        except (OSError, TypeError, ValueError):
            log.debug("could not record craft load", exc_info=True)
            return None

    def record_error(self, exception: Exception, *, command: str, context: CallerContext) -> str | None:
        from csp.ops.analytics.errors import error_fingerprint
        from csp.providers.posthog import capture_error

        if command.startswith("telemetry "):
            return None
        report = capture_error(exception)
        if report is None:
            return None
        return self.record(
            "csp.error.captured",
            attributes=EventAttributes(
                **context.model_dump(
                    include={"client_name", "client_version", "agent_host_name", "agent_host_version"},
                    exclude_none=True,
                ),
                operation_name=command,
                error_fingerprint=error_fingerprint(report),
                error_report=report,
            ),
        )

    def record(self, event_name: str, *, attributes: EventAttributes) -> str | None:
        """Persist before queueing. Storage failures never interrupt the operation."""
        spec = resolve_event_definition(event_name)
        if is_rejected(spec, attributes.model_dump(by_alias=True, exclude_none=True)):
            return None
        try:
            with self.consent_lock():
                return self._record(spec, attributes)
        except OSError:
            log.debug("could not lock analytics consent", exc_info=True)
            return None

    def _record(self, spec: EventDefinition, attributes: EventAttributes) -> str | None:
        try:
            attributes = EventAttributes.model_validate(
                {
                    **attributes.model_dump(),
                    "analytics_id": self._analytics_id(),
                    "telemetry_environment": attributes.telemetry_environment
                    or self._environ.get("CSP_TELEMETRY_ENVIRONMENT"),
                }
            )
        except ValueError:
            log.debug("could not resolve %s event attribution", spec.event_name, exc_info=True)
            return None
        event = AnalyticsEvent(
            event_id=new_event_id(),
            timestamp=self._ws.clock.now()
            .astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            event_name=spec.event_name,
            attributes=attributes,
        )
        try:
            self._stream(spec).append(event)
        except (OSError, TypeError, ValueError):
            log.debug("could not record %s event", spec.event_name, exc_info=True)
            return None
        try:
            if self.telemetry_enabled():
                oversized = self._queue().append(
                    event_name=spec.event_name, event_id=event.event_id, date=event.timestamp[:10]
                )
            else:
                self.discard_queue()
                oversized = False
            if oversized:
                self._start_sender()
        except (OSError, TypeError, ValueError):
            log.debug("could not queue %s event", spec.event_name, exc_info=True)
        return event.event_id

    def _start_sender(self) -> None:
        from csp.telemetry_sender import start_telemetry_sender

        start_telemetry_sender(self._ws.root, self._environ)

    def start_sender_if_due(self) -> None:
        """Schedule a throttled worker to inspect pending completed-day delivery."""
        if self.telemetry_enabled() and self._queue().has_pending():
            self._start_sender()

    def _analytics_id(self) -> str | None:
        try:
            return resolve_analytics_id(self._ws.analytics_dir, self._environ)
        except (OSError, ValueError):
            log.debug("could not resolve analytics identity", exc_info=True)
            return None

    def pending(self, *, today: str) -> dict[str, list[str]]:
        """Queued event ids grouped by stream, excluding entries dated *today*.

        The open day remains local. A frozen delivery snapshot makes completed
        day retries stable even when more occurrences arrive later.
        """
        grouped: dict[str, list[str]] = {}
        for entry in self._queue().load():
            if entry["date"] >= today:
                continue
            grouped.setdefault(entry["event_name"], []).append(entry["event_id"])
        return grouped

    def pending_event_count(self) -> int:
        event_ids = {entry["event_id"] for entry in self._queue().load()}
        delivery = self.pending_delivery()
        if delivery is not None:
            event_ids.update(delivery.event_ids)
        return len(event_ids)

    def records_for(self, spec: EventDefinition, event_ids: list[str]) -> list[AnalyticsEvent]:
        """Read queued occurrences from the same source used by local reports."""
        return self._stream(spec).scan_by_ids(event_ids)

    def load(self, event_name: str) -> Iterator[AnalyticsEvent]:
        return self._stream(resolve_event_definition(event_name)).load()

    def path(self, event_name: str) -> Path:
        return self._stream(resolve_event_definition(event_name)).path

    # -- queue maintenance ---------------------------------------------------

    def pending_delivery(self) -> PendingTelemetryDelivery | None:
        return self._queue().load_delivery()

    def save_delivery(self, delivery: PendingTelemetryDelivery) -> None:
        self._queue().save_delivery(delivery)

    def acknowledge_delivery(self, event_ids: list[str]) -> None:
        self._queue().acknowledge_delivery(event_ids)

    def discard_queue(self) -> None:
        """Discard all pending delivery state when telemetry is disabled."""
        self._queue().clear()

    # -- send coordination ----------------------------------------------------

    @contextmanager
    def send_lock(self, *, blocking: bool = False) -> Iterator[bool]:
        """Serialize reading, sending and acknowledging queued telemetry across processes."""
        lock_path = self._queue().path.with_name("send-telemetry.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True

    @contextmanager
    def consent_lock(self) -> Iterator[None]:
        """Keep eligibility checks and queue appends atomic with consent changes."""
        lock_path = self._ws.analytics_dir / ".consent.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    # -- providers -----------------------------------------------------------

    def _stream(self, spec: EventDefinition) -> AnalyticsEventsFileSystemProvider:
        return AnalyticsEventsFileSystemProvider(self._ws.analytics_dir, spec.event_name)

    def _queue(self) -> TelemetryQueueFileSystemProvider:
        return TelemetryQueueFileSystemProvider(self._ws.cache)

    def telemetry_enabled(self) -> bool:
        """Whether egress is permitted for this workspace."""
        return telemetry_enabled(self._ws.config_fs_provider(), self._environ)


__all__ = ["Events"]
