"""Review, search and mark the sessions agent hosts keep."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone

from csp.ops.forge import ParsedHint
from csp.ops.sessions import SessionMessage, SessionSearchReport, search_sessions, session_hints, session_messages
from csp.workflow.mining import pending_sessions
from csp.workspace import Workspace
from csp.workspace.providers.host_sessions_fs import (
    SessionChangedError,
    SessionRef,
    SessionSnapshot,
    SessionSource,
    SessionUnavailableError,
)

_UNREADABLE = (SessionChangedError, SessionUnavailableError, ValueError)


@dataclass(frozen=True)
class HostSessionReview:
    host: str
    session: str
    revision: str
    last_activity: str
    working_directory: str
    processed: bool
    hints: list[ParsedHint]
    messages: list[SessionMessage]


def list_sessions(
    ws: Workspace, *, unprocessed: bool = False, has_hints: bool = False, limit: int = 20
) -> list[HostSessionReview]:
    """Reviews of up to *limit* sessions, newest first.

    Unprocessed sessions are the completed ones whose current content has not been mined. A session
    that has no readable conversation or cannot be read stably is left out.
    """
    if limit < 1:
        raise ValueError("Supply a positive session limit")
    sessions, checkpoints = ws.host_sessions_fs_provider(), ws.mining_fs_provider()
    sources = pending_sessions(sessions, checkpoints) if unprocessed else sessions.discover()
    reviews: list[HostSessionReview] = []
    for source in sources:
        try:
            review = _review(ws, source.ref)
        except _UNREADABLE:
            continue
        if has_hints and not review.hints:
            continue
        reviews.append(review)
        if len(reviews) == limit:
            break
    return reviews


def show_session(ws: Workspace, session: str) -> HostSessionReview:
    """Review one session named by its full ID or an unambiguous part of it."""
    return _review(ws, _resolve(ws, session))


def mark_mined(ws: Workspace, session: str, revision: str) -> HostSessionReview:
    """Record that the content with *revision* was mined, if the session still has that content."""
    ref = _resolve(ws, session)
    sessions = ws.host_sessions_fs_provider()
    snapshot = sessions.snapshot(ref)
    if snapshot.revision != revision:
        raise ValueError("Session changed since review; show it again before marking processed")
    review = _review_of(ws, snapshot, processed=True)
    ws.mining_fs_provider().record(ref.host, ref.session_id, revision, verified_at=snapshot.read_at)
    return review


def search_transcripts(
    ws: Workspace, pattern: str, *, unprocessed: bool = False, limit: int, files_only: bool = False
) -> SessionSearchReport:
    """Search the transcripts the hosts keep, newest first."""
    sessions, checkpoints = ws.host_sessions_fs_provider(), ws.mining_fs_provider()
    sources: list[SessionSource] = pending_sessions(sessions, checkpoints) if unprocessed else sessions.discover()

    def transcripts() -> Iterator[tuple[str, str, str]]:
        for source in sources:
            try:
                snapshot = sessions.snapshot(source.ref)
                yield source.ref.session_id, sessions.jsonl_text(snapshot), sessions.display_path(source.ref)
            except _UNREADABLE:
                continue

    return search_sessions(pattern, transcripts(), limit=limit, files_only=files_only)


def _resolve(ws: Workspace, session: str) -> SessionRef:
    if not session or "/" in session or "\\" in session or session in {".", ".."}:
        raise ValueError("Supply a session ID")
    refs = [source.ref for source in ws.host_sessions_fs_provider().discover()]
    matches = [ref for ref in refs if ref.session_id == session] or [ref for ref in refs if session in ref.session_id]
    if not matches:
        raise FileNotFoundError(f"No session matching {session!r}")
    if len(matches) != 1:
        raise ValueError(f"Ambiguous session {session!r}; use a full session ID")
    return matches[0]


def _review(ws: Workspace, ref: SessionRef) -> HostSessionReview:
    return _review_of(ws, ws.host_sessions_fs_provider().snapshot(ref))


def _review_of(ws: Workspace, snapshot: SessionSnapshot, *, processed: bool | None = None) -> HostSessionReview:
    ref = snapshot.ref
    provider = ws.host_sessions_fs_provider()
    text = provider.jsonl_text(snapshot)
    try:
        messages = session_messages(provider.condensed(snapshot))
    except ValueError:
        messages = []
    if not messages:
        raise ValueError(f"Session {ref.session_id} contains no readable conversation")
    if processed is None:
        checkpoint = ws.mining_fs_provider().get(ref.host, ref.session_id)
        processed = checkpoint is not None and checkpoint.revision == snapshot.revision
    return HostSessionReview(
        ref.host,
        ref.session_id,
        snapshot.revision,
        _last_activity(messages, snapshot.read_at),
        _working_directory(text),
        processed,
        session_hints(text),
        messages,
    )


def _last_activity(messages: list[SessionMessage], read_at: float) -> str:
    stamps = []
    for message in messages:
        try:
            stamp = datetime.fromisoformat(message.timestamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        stamps.append(stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).astimezone(timezone.utc))
    return max(stamps, default=datetime.fromtimestamp(read_at, tz=timezone.utc)).isoformat()


def _working_directory(text: str) -> str:
    for line in text.split("\n"):
        if '"cwd"' not in line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("cwd"), str):
            return entry["cwd"]
    return ""
