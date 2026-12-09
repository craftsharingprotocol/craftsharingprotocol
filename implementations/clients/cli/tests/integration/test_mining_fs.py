"""Mining checkpoints hold identifiers and times only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.workspace import Workspace
from csp.workspace.providers.mining_fs import MiningCheckpointFileSystemProvider
from tests.host_session_helpers import CLAUDE_ID, MovableClock

REVISION = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


@pytest.fixture
def clock() -> MovableClock:
    return MovableClock()


@pytest.fixture
def checkpoints(tmp_path: Path, clock: MovableClock) -> MiningCheckpointFileSystemProvider:
    return MiningCheckpointFileSystemProvider(tmp_path / "mining", clock)


def test_an_unmined_session_has_no_checkpoint(checkpoints: MiningCheckpointFileSystemProvider) -> None:
    assert checkpoints.get("claude", CLAUDE_ID) is None


def test_a_checkpoint_round_trips_with_its_two_times(
    checkpoints: MiningCheckpointFileSystemProvider, clock: MovableClock
) -> None:
    checkpoints.record("claude", CLAUDE_ID, REVISION, verified_at=clock.seconds - 30)

    saved = checkpoints.get("claude", CLAUDE_ID)

    assert saved is not None
    assert (saved.host, saved.session_id, saved.revision) == ("claude", CLAUDE_ID, REVISION)
    assert saved.mined_at.timestamp() == clock.seconds
    assert saved.verified_at.timestamp() == clock.seconds - 30


def test_a_checkpoint_file_holds_nothing_but_identifiers_and_times(
    checkpoints: MiningCheckpointFileSystemProvider, tmp_path: Path, clock: MovableClock
) -> None:
    checkpoints.record("devin", "abc-123", REVISION, verified_at=clock.seconds)

    path = tmp_path / "mining" / "devin" / "abc-123.json"

    assert set(json.loads(path.read_text())) == {
        "schema_version",
        "host",
        "session_id",
        "revision",
        "mined_at",
        "verified_at",
    }
    assert [item for item in (tmp_path / "mining").rglob("*") if item.is_file()] == [path]


def test_verifying_moves_only_the_verification_time(
    checkpoints: MiningCheckpointFileSystemProvider, clock: MovableClock
) -> None:
    mined = checkpoints.record("claude", CLAUDE_ID, REVISION, verified_at=clock.seconds)
    clock.seconds += 7200

    checkpoints.verify("claude", CLAUDE_ID, verified_at=clock.seconds)
    saved = checkpoints.get("claude", CLAUDE_ID)

    assert saved is not None
    assert saved.mined_at == mined.mined_at
    assert saved.revision == REVISION
    assert saved.verified_at.timestamp() == clock.seconds


def test_verifying_an_unmined_session_records_nothing(checkpoints: MiningCheckpointFileSystemProvider) -> None:
    assert checkpoints.verify("claude", CLAUDE_ID, verified_at=1.0) is None
    assert checkpoints.get("claude", CLAUDE_ID) is None


def test_mining_changed_content_replaces_the_checkpoint(
    checkpoints: MiningCheckpointFileSystemProvider, clock: MovableClock
) -> None:
    checkpoints.record("claude", CLAUDE_ID, REVISION, verified_at=clock.seconds)
    clock.seconds += 3600
    checkpoints.record("claude", CLAUDE_ID, OTHER, verified_at=clock.seconds)

    saved = checkpoints.get("claude", CLAUDE_ID)

    assert saved is not None and saved.revision == OTHER and saved.mined_at.timestamp() == clock.seconds


@pytest.mark.parametrize(
    ("host", "session_id"),
    [("codex", CLAUDE_ID), ("claude", "../escape"), ("claude", ""), ("../claude", CLAUDE_ID), ("claude", "a/b")],
)
def test_an_invalid_session_is_refused(
    checkpoints: MiningCheckpointFileSystemProvider, host: str, session_id: str
) -> None:
    with pytest.raises(ValueError, match="invalid session"):
        checkpoints.record(host, session_id, REVISION, verified_at=1.0)
    with pytest.raises(ValueError, match="invalid session"):
        checkpoints.get(host, session_id)


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"schema_version": 1}', '{"schema_version": 9}'])
def test_an_unreadable_checkpoint_leaves_the_session_pending(
    checkpoints: MiningCheckpointFileSystemProvider, tmp_path: Path, content: str
) -> None:
    path = tmp_path / "mining" / "claude" / f"{CLAUDE_ID}.json"
    path.parent.mkdir(parents=True)
    path.write_text(content)

    assert checkpoints.get("claude", CLAUDE_ID) is None


def test_a_checkpoint_naming_another_session_is_ignored(
    checkpoints: MiningCheckpointFileSystemProvider, tmp_path: Path, clock: MovableClock
) -> None:
    checkpoints.record("claude", "other-session", REVISION, verified_at=clock.seconds)
    (tmp_path / "mining" / "claude" / "other-session.json").rename(tmp_path / "mining" / "claude" / f"{CLAUDE_ID}.json")

    assert checkpoints.get("claude", CLAUDE_ID) is None


def test_the_workspace_keeps_checkpoints_in_the_vault_data_directory(tmp_path: Path) -> None:
    workspace = Workspace(root=tmp_path)
    workspace.mining_fs_provider().record("claude", CLAUDE_ID, REVISION, verified_at=1.0)

    assert (tmp_path / "vault" / "data" / "mining" / "claude" / f"{CLAUDE_ID}.json").is_file()


def test_the_workspace_reads_hosts_from_their_configured_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_dir = tmp_path / "claude-config"
    monkeypatch.delenv("CSP_CLAUDE_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("DEVIN_AGENT_LOGS_DIR", str(tmp_path / "devin-logs"))
    from tests.host_session_helpers import write_claude, write_devin

    write_claude(claude_dir / "projects")
    write_devin(tmp_path / "devin-logs")

    found = Workspace(root=tmp_path / "ws", claude_config_dir=claude_dir).host_sessions_fs_provider().discover()

    assert sorted(source.ref.host for source in found) == ["claude", "devin"]
