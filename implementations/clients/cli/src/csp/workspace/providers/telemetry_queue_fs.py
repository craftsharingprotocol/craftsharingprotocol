"""TelemetryQueueFileSystemProvider: the one gate between local collection and PostHog.

Lives at ``<cache_dir>/telemetry/queue.jsonl``. Holds pointers, not
payloads: one line per event that is allowed to be sent, naming the stream it
lives in and its ``event_id``.

Appends, removal, and clearing share a lock so rewriting the queue preserves
concurrent additions.

``append`` reports whether the queue has reached ``MAX_QUEUE_BYTES`` so
``Events.record`` can schedule delivery. Entries remain until acknowledged or
consent is withdrawn; this threshold does not cap disk use.
"""

from __future__ import annotations

import fcntl
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from csp.formats.events import PendingTelemetryDelivery
from csp.io import dump_jsonl_line, parse_jsonl_line
from csp.workspace.providers._io import append_jsonl_atomic, resolve_dir, write_text_atomic

log = logging.getLogger(__name__)

QUEUE_FILENAME = "queue.jsonl"
_SCHEMA_VERSION = 1

# Backlog size that prompts the caller to schedule delivery.
MAX_QUEUE_BYTES = 1_000_000


class TelemetryQueueFileSystemProvider:
    """Own queued event pointers and immutable delivery snapshots."""

    def __init__(self, cache_dir: Path) -> None:
        self._dir = resolve_dir(cache_dir) / "telemetry"
        self._path = self._dir / QUEUE_FILENAME
        self._delivery_path = self._dir / "pending_delivery.json"

    @property
    def path(self) -> Path:
        return self._path

    def has_pending(self) -> bool:
        """Check for work without reading queue contents in the foreground."""
        for path in (self._path, self._delivery_path):
            try:
                if path.stat().st_size:
                    return True
            except FileNotFoundError:
                continue
        return False

    def load_delivery(self) -> PendingTelemetryDelivery | None:
        try:
            return PendingTelemetryDelivery.model_validate_json(self._delivery_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def save_delivery(self, delivery: PendingTelemetryDelivery) -> None:
        """Persist the immutable retry payload before attempting HTTP delivery."""
        with self._locked():
            write_text_atomic(self._delivery_path, delivery.model_dump_json(by_alias=True))

    def acknowledge_delivery(self, event_ids: Iterable[str]) -> None:
        with self._locked():
            self._remove(set(event_ids))
            # Removing queue entries first makes a crash replay the same UUIDs.
            self._delivery_path.unlink(missing_ok=True)

    def append(self, *, event_name: str, event_id: str, date: str) -> bool:
        """Queue one event for sending. *date* is the event's day, used to hold back today.

        Returns whether the queue has grown to or past ``MAX_QUEUE_BYTES`` as of
        this write, so a caller can trigger an immediate send instead of letting
        an undrained backlog grow without bound.
        """
        line = (
            dump_jsonl_line(
                {"schema_version": _SCHEMA_VERSION, "event_name": event_name, "event_id": event_id, "date": date}
            )
            + "\n"
        ).encode("utf-8")
        with self._locked():
            append_jsonl_atomic(self._path, line)
            return self._path.stat().st_size >= MAX_QUEUE_BYTES

    def load(self) -> Iterator[dict[str, Any]]:
        """Yield every well-formed queue entry. Malformed lines are skipped, not fatal."""
        if not self._path.exists():
            return
        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError:
            log.debug("could not read telemetry queue %s", self._path, exc_info=True)
            return
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            entry = parse_jsonl_line(line)
            if entry is None:
                log.debug("skipping malformed telemetry queue entry")
                continue
            event_name, event_id, date = entry.get("event_name"), entry.get("event_id"), entry.get("date")
            if not isinstance(event_name, str) or not isinstance(event_id, str) or not isinstance(date, str):
                log.debug("skipping telemetry queue entry with unexpected shape")
                continue
            yield {"event_name": event_name, "event_id": event_id, "date": date}

    def _remove(self, event_ids: set[str]) -> None:
        kept = [entry for entry in self.load() if entry["event_id"] not in event_ids]
        self._write(kept)

    def clear(self) -> None:
        """Discard all pending delivery state when telemetry is disabled."""
        with self._locked():
            self._path.unlink(missing_ok=True)
            self._delivery_path.unlink(missing_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        lock_path = self._path.with_name(self._path.name + ".lock")
        with lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _write(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            self._path.unlink(missing_ok=True)
            return
        write_text_atomic(
            self._path,
            "".join(
                dump_jsonl_line(
                    {
                        "schema_version": _SCHEMA_VERSION,
                        "event_name": entry["event_name"],
                        "event_id": entry["event_id"],
                        "date": entry["date"],
                    }
                )
                + "\n"
                for entry in entries
            ),
        )
