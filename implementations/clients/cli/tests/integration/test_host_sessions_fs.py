"""Host-kept sessions are discovered and read in place, never copied."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from csp.workspace.providers import host_sessions_fs
from csp.workspace.providers.host_sessions_fs import (
    IDLE_SECONDS,
    SessionChangedError,
    SessionRef,
    SessionUnavailableError,
)
from tests.host_session_helpers import (
    ATIF_SESSION_ID,
    CLAUDE_ID,
    MovableClock,
    claude_transcript,
    host_sessions,
    write_claude,
    write_devin,
)

NOW = MovableClock().seconds


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


def test_both_hosts_are_discovered_newest_first(tmp_path: Path, clock: MovableClock) -> None:
    write_claude(tmp_path / "claude" / "projects", age=3600, now=NOW)
    write_devin(tmp_path / "devin" / "agent_logs", age=60, now=NOW)

    found = host_sessions(tmp_path, clock).discover()

    assert [source.ref for source in found] == [SessionRef("devin", ATIF_SESSION_ID), SessionRef("claude", CLAUDE_ID)]
    assert found[0].modified == NOW - 60


def test_nothing_is_found_when_a_host_keeps_no_sessions(tmp_path: Path, clock: MovableClock) -> None:
    assert host_sessions(tmp_path, clock).discover() == []


def test_unusable_entries_are_ignored(tmp_path: Path, clock: MovableClock) -> None:
    projects = tmp_path / "claude" / "projects"
    write_claude(projects)
    write_claude(projects, "bad id.with.dots")
    (projects / "-work-app" / "notes.txt").write_text("not a session")
    (projects / "-work-app" / "other.condensed.jsonl").write_text("{}")
    (projects / "stray.jsonl").write_text("{}")
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(claude_transcript())
    (projects / "-work-app" / "linked.jsonl").symlink_to(outside)
    (tmp_path / "linked-project").mkdir()
    (projects / "-linked").symlink_to(tmp_path / "linked-project", target_is_directory=True)
    agent_logs = tmp_path / "devin" / "agent_logs"
    agent_logs.mkdir(parents=True)
    (agent_logs / "other-name.json").write_text("{}")

    assert [source.ref for source in host_sessions(tmp_path, clock).discover()] == [SessionRef("claude", CLAUDE_ID)]


def test_the_newest_file_stands_for_a_session_held_in_two_projects(tmp_path: Path, clock: MovableClock) -> None:
    projects = tmp_path / "claude" / "projects"
    write_claude(projects, project="-old", data=claude_transcript("old text for the retry"), age=500, now=NOW)
    write_claude(projects, project="-new", data=claude_transcript("new text for the retry"), age=100, now=NOW)
    sessions = host_sessions(tmp_path, clock)

    assert [source.modified for source in sessions.discover()] == [NOW - 100]
    assert b"new text" in sessions.snapshot(SessionRef("claude", CLAUDE_ID)).data


def test_only_idle_sessions_are_completed(tmp_path: Path, clock: MovableClock) -> None:
    projects = tmp_path / "claude" / "projects"
    write_claude(projects, "idle", age=IDLE_SECONDS, now=NOW)
    write_claude(projects, "active", age=IDLE_SECONDS - 1, now=NOW)

    assert [source.ref.session_id for source in host_sessions(tmp_path, clock).completed()] == ["idle"]


def test_a_snapshot_is_the_exact_bytes_and_their_digest(tmp_path: Path, clock: MovableClock) -> None:
    data = claude_transcript()
    path = write_claude(tmp_path / "claude" / "projects", data=data)

    snapshot = host_sessions(tmp_path, clock).snapshot(SessionRef("claude", CLAUDE_ID))

    assert snapshot.data == data
    assert snapshot.revision == "sha256:" + hashlib.sha256(data).hexdigest()
    assert snapshot.read_at == clock.seconds
    assert path.read_bytes() == data


def test_reading_leaves_no_copy_in_the_workspace(tmp_path: Path, clock: MovableClock) -> None:
    write_claude(tmp_path / "claude" / "projects")
    before = sorted(tmp_path.rglob("*"))

    host_sessions(tmp_path, clock).snapshot(SessionRef("claude", CLAUDE_ID))

    assert sorted(tmp_path.rglob("*")) == before


def test_a_session_the_host_no_longer_keeps_is_unavailable(tmp_path: Path, clock: MovableClock) -> None:
    with pytest.raises(SessionUnavailableError):
        host_sessions(tmp_path, clock).snapshot(SessionRef("claude", CLAUDE_ID))


def test_a_transcript_that_changes_while_read_is_refused(
    tmp_path: Path, clock: MovableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_claude(tmp_path / "claude" / "projects")
    readings = iter(range(100))
    monkeypatch.setattr(host_sessions_fs, "_fingerprint", lambda info: (next(readings),))

    with pytest.raises(SessionChangedError):
        host_sessions(tmp_path, clock).snapshot(SessionRef("claude", CLAUDE_ID))


def test_a_claude_snapshot_condenses_to_its_conversation(tmp_path: Path, clock: MovableClock) -> None:
    write_claude(tmp_path / "claude" / "projects")
    sessions = host_sessions(tmp_path, clock)

    condensed = sessions.condensed(sessions.snapshot(SessionRef("claude", CLAUDE_ID)))

    assert "retry test" in condensed and condensed.endswith("\n")


def test_a_devin_export_condenses_to_its_conversation(tmp_path: Path, clock: MovableClock) -> None:
    write_devin(tmp_path / "devin" / "agent_logs")
    sessions = host_sessions(tmp_path, clock)

    condensed = sessions.condensed(sessions.snapshot(SessionRef("devin", ATIF_SESSION_ID)))

    assert condensed.strip()
    assert "System preamble" not in condensed


def test_a_devin_export_naming_another_session_is_refused(tmp_path: Path, clock: MovableClock) -> None:
    write_devin(tmp_path / "devin" / "agent_logs", "someone-else")
    sessions = host_sessions(tmp_path, clock)

    with pytest.raises(ValueError, match="another session"):
        sessions.condensed(sessions.snapshot(SessionRef("devin", "someone-else")))


def test_a_session_without_a_conversation_does_not_condense(tmp_path: Path, clock: MovableClock) -> None:
    write_claude(tmp_path / "claude" / "projects", data=b'{"type": "system"}\n')
    sessions = host_sessions(tmp_path, clock)

    with pytest.raises(ValueError, match="no usable conversation"):
        sessions.condensed(sessions.snapshot(SessionRef("claude", CLAUDE_ID)))
