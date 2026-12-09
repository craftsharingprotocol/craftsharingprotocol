"""A session is pending until its current content has been mined."""

from __future__ import annotations

from pathlib import Path

import pytest

from csp.workflow.mining import pending_sessions
from csp.workspace.providers import host_sessions_fs
from csp.workspace.providers.host_sessions_fs import IDLE_SECONDS, SessionRef
from csp.workspace.providers.mining_fs import MiningCheckpointFileSystemProvider
from tests.host_session_helpers import CLAUDE_ID, MovableClock, claude_transcript, host_sessions, write_claude

DAY = 24 * 3600


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


@pytest.fixture
def projects(tmp_path: Path) -> Path:
    return tmp_path / "claude" / "projects"


@pytest.fixture
def checkpoints(tmp_path: Path, clock: MovableClock) -> MiningCheckpointFileSystemProvider:
    return MiningCheckpointFileSystemProvider(tmp_path / "mining", clock)


def _ids(pending: list) -> list[str]:
    return [source.ref.session_id for source in pending]


def _mine(sessions, checkpoints, ref: SessionRef) -> None:
    snapshot = sessions.snapshot(ref)
    checkpoints.record(ref.host, ref.session_id, snapshot.revision, verified_at=snapshot.read_at)


def test_a_completed_session_never_mined_is_pending(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints
) -> None:
    write_claude(projects, age=IDLE_SECONDS, now=clock.seconds)

    assert _ids(pending_sessions(host_sessions(tmp_path, clock), checkpoints)) == [CLAUDE_ID]


def test_a_session_still_being_written_is_not_pending(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints
) -> None:
    write_claude(projects, age=IDLE_SECONDS - 1, now=clock.seconds)

    assert pending_sessions(host_sessions(tmp_path, clock), checkpoints) == []


def test_a_mined_session_is_skipped_without_reading_it(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    clock.seconds += DAY
    monkeypatch.setattr(sessions, "snapshot", lambda ref: pytest.fail("an unmodified transcript must not be read"))

    assert pending_sessions(sessions, checkpoints) == []


def test_a_touched_file_with_the_same_content_is_not_mined_again_and_is_not_read_twice(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints
) -> None:
    path = write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    mined_at = checkpoints.get("claude", CLAUDE_ID).mined_at
    clock.seconds += DAY
    import os

    os.utime(path, (clock.seconds - 3600, clock.seconds - 3600))

    assert pending_sessions(sessions, checkpoints) == []

    saved = checkpoints.get("claude", CLAUDE_ID)
    assert saved.mined_at == mined_at
    assert saved.verified_at.timestamp() == clock.seconds


def test_a_touched_file_is_read_once_and_then_skipped(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    path = write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    clock.seconds += DAY
    os.utime(path, (clock.seconds - 3600, clock.seconds - 3600))
    pending_sessions(sessions, checkpoints)
    clock.seconds += 60
    monkeypatch.setattr(sessions, "snapshot", lambda ref: pytest.fail("the verified checkpoint must skip the read"))

    assert pending_sessions(sessions, checkpoints) == []


def test_changed_content_is_pending_again(tmp_path: Path, clock: MovableClock, projects: Path, checkpoints) -> None:
    path = write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    clock.seconds += DAY
    path.write_bytes(claude_transcript("A resumed session adds a different request to fix the build"))
    import os

    os.utime(path, (clock.seconds - 3600, clock.seconds - 3600))

    assert _ids(pending_sessions(sessions, checkpoints)) == [CLAUDE_ID]


def test_a_transcript_that_cannot_be_read_stably_stays_out_of_the_run(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    path = write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    clock.seconds += DAY
    os.utime(path, (clock.seconds - 3600, clock.seconds - 3600))
    readings = iter(range(100))
    monkeypatch.setattr(host_sessions_fs, "_fingerprint", lambda info: (next(readings),))

    assert pending_sessions(sessions, checkpoints) == []
    assert checkpoints.get("claude", CLAUDE_ID).verified_at.timestamp() < clock.seconds - 3600


def test_verification_is_stamped_with_the_time_before_the_read(
    tmp_path: Path, clock: MovableClock, projects: Path, checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    path = write_claude(projects, age=DAY, now=clock.seconds)
    sessions = host_sessions(tmp_path, clock)
    _mine(sessions, checkpoints, SessionRef("claude", CLAUDE_ID))
    clock.seconds += DAY
    os.utime(path, (clock.seconds - 3600, clock.seconds - 3600))
    started = clock.seconds
    fingerprint = host_sessions_fs._fingerprint

    def slow_fingerprint(info):
        clock.seconds += 120
        return fingerprint(info)

    monkeypatch.setattr(host_sessions_fs, "_fingerprint", slow_fingerprint)
    pending_sessions(sessions, checkpoints)

    assert checkpoints.get("claude", CLAUDE_ID).verified_at.timestamp() == started
