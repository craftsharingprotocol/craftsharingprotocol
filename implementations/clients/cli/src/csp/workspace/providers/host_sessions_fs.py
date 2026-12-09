"""Session transcripts that agent hosts keep, read in place.

Nothing here copies a transcript into the CSP workspace. A snapshot is a stable read of one
host-owned file, identified by the SHA-256 of its bytes.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from csp.clock import Clock
from csp.ops.sessions import atif_to_jsonl, condense_text

IDLE_SECONDS = 15 * 60
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")
_DEVIN_PREFIX = "devin-"


class SessionUnavailableError(LookupError):
    """The host no longer keeps the session."""


class SessionChangedError(ValueError):
    """The session changed while it was being read."""


@dataclass(frozen=True)
class SessionRef:
    host: str
    session_id: str


@dataclass(frozen=True)
class SessionSource:
    """A session the host keeps and the time its transcript was last modified, in Unix seconds."""

    ref: SessionRef
    modified: float


@dataclass(frozen=True)
class SessionSnapshot:
    """One stable read. ``read_at`` is the time just before it, in Unix seconds."""

    ref: SessionRef
    data: bytes
    revision: str
    read_at: float


class HostSessionsFileSystemProvider:
    """Discover and read the Claude Code and Devin sessions the hosts keep.

    Claude Code keeps ``<projects>/<project>/<session-id>.jsonl``. Devin keeps an ATIF export,
    ``<agent_logs>/devin-<session-id>.json``, only for sessions launched with ``--export``.
    A session is identified by its host and ID. When a host holds the same ID in several files,
    the most recently modified one is the session.
    """

    def __init__(self, *, claude_projects: Path, devin_agent_logs: Path, clock: Clock) -> None:
        self._claude_projects = claude_projects
        self._devin_agent_logs = devin_agent_logs
        self._clock = clock

    def discover(self) -> list[SessionSource]:
        """Every session the hosts keep, newest first."""
        newest: dict[SessionRef, tuple[float, Path]] = {}
        for ref, path, modified in self._files():
            if ref not in newest or modified > newest[ref][0]:
                newest[ref] = (modified, path)
        found = [SessionSource(ref, modified) for ref, (modified, _) in newest.items()]
        return sorted(found, key=lambda source: (-source.modified, source.ref.host, source.ref.session_id))

    def completed(self, *, idle_seconds: float = IDLE_SECONDS) -> list[SessionSource]:
        """Sessions whose transcript has not changed for *idle_seconds*."""
        cutoff = self._clock.timestamp() - idle_seconds
        return [source for source in self.discover() if source.modified <= cutoff]

    def snapshot(self, ref: SessionRef) -> SessionSnapshot:
        """Read the session once, refusing a transcript that changed while it was read."""
        matches = [(modified, path) for found, path, modified in self._files() if found == ref]
        if not matches:
            raise SessionUnavailableError(f"{ref.host} no longer keeps session {ref.session_id}")
        path = max(matches)[1]
        read_at = self._clock.timestamp()
        try:
            with path.open("rb") as source:
                before = _fingerprint(os.fstat(source.fileno()))
                data = source.read()
                after = _fingerprint(os.fstat(source.fileno()))
            current = _fingerprint(path.stat())
        except FileNotFoundError as exc:
            raise SessionUnavailableError(f"{ref.host} no longer keeps session {ref.session_id}") from exc
        if before != after or after != current:
            raise SessionChangedError(f"session {ref.session_id} changed while it was read")
        return SessionSnapshot(ref, data, "sha256:" + hashlib.sha256(data).hexdigest(), read_at)

    def jsonl_text(self, snapshot: SessionSnapshot) -> str:
        """The snapshot as JSONL conversation records. A Devin ATIF export is converted."""
        text = snapshot.data.decode("utf-8", errors="replace")
        if snapshot.ref.host != "devin":
            return text
        session_id, lines = atif_to_jsonl(text)
        if session_id != snapshot.ref.session_id:
            raise ValueError("the Devin export names another session")
        return "\n".join(lines) + "\n"

    def condensed(self, snapshot: SessionSnapshot) -> str:
        """The condensed JSONL text of a snapshot. Raises ``ValueError`` when it holds no conversation."""
        condensed = condense_text(self.jsonl_text(snapshot).split("\n"))
        if not condensed:
            raise ValueError(f"session {snapshot.ref.session_id} holds no usable conversation")
        return "\n".join(condensed) + "\n"

    def display_path(self, ref: SessionRef) -> str:
        """Where the host keeps the session, for display only. Do not use it for I/O."""
        matches = [(modified, path) for found, path, modified in self._files() if found == ref]
        return str(max(matches)[1]) if matches else f"{ref.host}:{ref.session_id}"

    def _files(self) -> Iterator[tuple[SessionRef, Path, float]]:
        yield from self._claude_files()
        yield from self._devin_files()

    def _claude_files(self) -> Iterator[tuple[SessionRef, Path, float]]:
        for project in _entries(self._claude_projects):
            if project.is_symlink() or not project.is_dir():
                continue
            for path in _entries(project):
                if path.suffix == ".jsonl" and not path.name.endswith(".condensed.jsonl"):
                    yield from _session_file("claude", path.stem, path)

    def _devin_files(self) -> Iterator[tuple[SessionRef, Path, float]]:
        for path in _entries(self._devin_agent_logs):
            if path.suffix == ".json" and path.stem.startswith(_DEVIN_PREFIX):
                yield from _session_file("devin", path.stem.removeprefix(_DEVIN_PREFIX), path)


def _entries(directory: Path) -> list[Path]:
    try:
        return sorted(directory.iterdir())
    except OSError:
        return []


def _session_file(host: str, session_id: str, path: Path) -> Iterator[tuple[SessionRef, Path, float]]:
    if _SESSION_ID.fullmatch(session_id) is None:
        return
    try:
        info = path.lstat()
    except OSError:
        return
    if path.is_symlink() or not path.is_file():
        return
    yield SessionRef(host, session_id), path, info.st_mtime


def _fingerprint(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
