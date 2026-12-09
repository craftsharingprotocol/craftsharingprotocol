"""Persistent canonical analytics event streams."""

from __future__ import annotations

import fcntl
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import get_args

from csp.formats.events import AnalyticsEvent, EventAttribution, EventName
from csp.io import dump_jsonl_line, parse_jsonl_line
from csp.workspace.providers._io import MAX_RECORD_BYTES, RecordTooLargeError, append_jsonl_atomic, resolve_dir

__all__ = ["MAX_RECORD_BYTES", "RecordTooLargeError", "AnalyticsEventsFileSystemProvider"]

log = logging.getLogger(__name__)


class AnalyticsEventsFileSystemProvider:
    """Append and scan a retained event stream in the workspace analytics directory."""

    def __init__(self, directory: Path, event_name: str) -> None:
        if event_name not in get_args(EventName):
            raise ValueError(f"unknown analytics event name {event_name!r}")
        self._dir = resolve_dir(directory)
        self._event_name = event_name
        self._path = self._dir / f"{event_name}.jsonl"
        self._lock_path = self._dir / f".{event_name}.lock"

    @property
    def path(self) -> Path:
        return self._path

    def append(self, record: AnalyticsEvent[EventAttribution]) -> None:
        if record.event_name != self._event_name:
            raise ValueError(f"event {record.event_name!r} does not belong in {self._event_name!r}")
        line = (dump_jsonl_line(record.model_dump(by_alias=True, exclude_none=True)) + "\n").encode("utf-8")
        with self._locked(fcntl.LOCK_EX):
            append_jsonl_atomic(self._path, line)

    def load(self) -> Iterator[AnalyticsEvent]:
        if not self._path.exists():
            return
        with self._locked(fcntl.LOCK_SH), self._path.open(encoding="utf-8") as stream:
            for line in stream:
                document = parse_jsonl_line(line)
                if document is None:
                    continue
                try:
                    record = AnalyticsEvent.parse(document)
                except ValueError:
                    log.debug("skipping unreadable analytics event in %s", self._path, exc_info=True)
                    continue
                if record.event_name == self._event_name:
                    yield record

    def scan_by_ids(self, event_ids: Iterable[str]) -> list[AnalyticsEvent]:
        wanted = set(event_ids)
        found = []
        if not wanted:
            return found
        for record in self.load():
            if record.event_id in wanted:
                found.append(record)
                wanted.remove(record.event_id)
                if not wanted:
                    break
        return found

    @contextmanager
    def _locked(self, flag: int) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, flag)
            yield
