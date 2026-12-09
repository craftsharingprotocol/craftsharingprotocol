"""Mining checkpoints under ``<root>/<host>/<session-id>.json``."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from csp.clock import Clock
from csp.formats.mining import MiningCheckpoint, SessionHost, SessionId
from csp.workspace.providers._io import resolve_dir, write_text_atomic

_log = logging.getLogger(__name__)

_HOST = TypeAdapter(SessionHost)
_SESSION_ID = TypeAdapter(SessionId)


class MiningCheckpointFileSystemProvider:
    """One checkpoint per host session. A missing or unreadable checkpoint means the session is pending."""

    def __init__(self, root: Path, clock: Clock) -> None:
        self._root = resolve_dir(root)
        self._clock = clock

    def get(self, host: str, session_id: str) -> MiningCheckpoint | None:
        path = self._path(host, session_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("a checkpoint is a JSON object")
            checkpoint = MiningCheckpoint.parse(raw)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, ValidationError) as exc:
            _log.warning("ignoring unreadable mining checkpoint %s/%s: %s", host, session_id, exc)
            return None
        if (checkpoint.host, checkpoint.session_id) != (host, session_id):
            _log.warning("ignoring mining checkpoint %s/%s that names another session", host, session_id)
            return None
        return checkpoint

    def record(self, host: str, session_id: str, revision: str, *, verified_at: float) -> MiningCheckpoint:
        """Save that *revision* of the session was mined. *verified_at* is the time its content was read."""
        self._path(host, session_id)
        checkpoint = MiningCheckpoint(
            host=host,  # type: ignore[arg-type]
            session_id=session_id,
            revision=revision,
            mined_at=self._clock.now(),
            verified_at=_utc(verified_at),
        )
        self._write(checkpoint)
        return checkpoint

    def verify(self, host: str, session_id: str, *, verified_at: float) -> MiningCheckpoint | None:
        """Record that the stored revision still matches the session. It leaves ``mined_at`` unchanged."""
        checkpoint = self.get(host, session_id)
        if checkpoint is None:
            return None
        checkpoint = checkpoint.model_copy(update={"verified_at": _utc(verified_at)})
        self._write(checkpoint)
        return checkpoint

    def _write(self, checkpoint: MiningCheckpoint) -> None:
        path = self._path(checkpoint.host, checkpoint.session_id)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_text_atomic(path, checkpoint.model_dump_json(by_alias=True) + "\n")

    def _path(self, host: str, session_id: str) -> Path:
        try:
            return self._root / _HOST.validate_python(host) / f"{_SESSION_ID.validate_python(session_id)}.json"
        except ValidationError as exc:
            raise ValueError(f"invalid session {host!r}/{session_id!r}") from exc


def _utc(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)
