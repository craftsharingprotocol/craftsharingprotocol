"""Fixtures for tests of host-kept sessions and their mining checkpoints."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

from csp.workspace.providers.host_sessions_fs import HostSessionsFileSystemProvider

FIXTURES = Path(__file__).parent / "fixtures"
ATIF_SESSION_ID = "fixture-atif-session"
CLAUDE_ID = "5b0c1f3e-1d2a-4c55-9a77-0f2f5c1d9e10"


@dataclass
class MovableClock:
    seconds: float = 1_800_000_000.0

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.seconds, tz=timezone.utc)

    def today(self) -> date:
        return self.now().date()

    def timestamp(self) -> float:
        return self.seconds


def claude_transcript(text: str = "Please help me fix the flaky retry test in the worker") -> bytes:
    lines = [
        {"type": "user", "message": {"role": "user", "content": text}, "timestamp": "2026-11-01T10:00:00Z"},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "I will look at the retry test now."}],
            },
            "timestamp": "2026-11-01T10:00:05Z",
        },
    ]
    return ("\n".join(json.dumps(line) for line in lines) + "\n").encode()


def write_claude(
    projects: Path,
    session_id: str = CLAUDE_ID,
    *,
    project: str = "-work-app",
    data: bytes | None = None,
    age: float = 0.0,
    now: float = 0.0,
) -> Path:
    path = projects / project / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if data is not None else claude_transcript())
    set_age(path, age, now)
    return path


def write_devin(agent_logs: Path, session_id: str = ATIF_SESSION_ID, *, age: float = 0.0, now: float = 0.0) -> Path:
    agent_logs.mkdir(parents=True, exist_ok=True)
    path = agent_logs / f"devin-{session_id}.json"
    shutil.copyfile(FIXTURES / "atif_v1_session.json", path)
    set_age(path, age, now)
    return path


def set_age(path: Path, age: float, now: float) -> None:
    """Make *path* look last modified *age* seconds before the clock reading *now*."""
    if now:
        os.utime(path, (now - age, now - age))


def host_sessions(tmp_path: Path, clock: MovableClock) -> HostSessionsFileSystemProvider:
    return HostSessionsFileSystemProvider(
        claude_projects=tmp_path / "claude" / "projects",
        devin_agent_logs=tmp_path / "devin" / "agent_logs",
        clock=clock,
    )


@dataclass(frozen=True)
class HostDirs:
    projects: Path
    agent_logs: Path


def host_env(monkeypatch, tmp_path: Path) -> HostDirs:
    """Point the CLI at host session directories under *tmp_path* instead of the user's real ones."""
    dirs = HostDirs(tmp_path / "host" / "claude" / "projects", tmp_path / "host" / "devin" / "agent_logs")
    monkeypatch.setenv("CSP_CLAUDE_SESSIONS_DIR", str(dirs.projects))
    monkeypatch.setenv("DEVIN_AGENT_LOGS_DIR", str(dirs.agent_logs))
    return dirs
