"""Unit tests for csp.workflow.forge — audit gate and save coverage."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.workflow.forge import gather_page
from csp.workspace import Workspace
from csp.workspace.providers.host_sessions_fs import SessionRef
from tests.host_session_helpers import HostDirs, host_env, write_claude

_runner = CliRunner()


# ---------------------------------------------------------------------------
# Audit gate: missing audit block -> AuditRequiredError
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# skip_audit=True bypasses check entirely
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# save_one(session_id=...) pre-marks the live session processed
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# A corrupt verdict file must be reported cleanly, not crash with a traceback
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Audit only checks selected crafts, not declined ones
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# gather_page: pagination, cursor, payload size
# ---------------------------------------------------------------------------

HOUR = 3600


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HostDirs:
    return host_env(monkeypatch, tmp_path)


def _make_sessions(hosts: HostDirs, n: int) -> list[str]:
    """*n* completed sessions, returned newest first."""
    ids = [f"session-{i:04d}" for i in range(n)]
    for number, session_id in enumerate(ids):
        write_claude(hosts.projects, session_id, age=HOUR + number * 60, now=time.time())
    return ids


def test_gather_page_names_are_session_ids(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 1)
    out = gather_page(tmp_paths)
    assert out.names == ids


def test_gather_page_empty(tmp_paths: Workspace, hosts: HostDirs) -> None:
    out = gather_page(tmp_paths)
    assert out.names == []
    assert out.count == 0
    assert out.next_cursor is None


def test_gather_page_skips_mined_and_active_sessions(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 3)
    write_claude(hosts.projects, "still-active", age=60, now=time.time())
    snapshot = tmp_paths.host_sessions_fs_provider().snapshot(SessionRef("claude", ids[1]))
    tmp_paths.mining_fs_provider().record("claude", ids[1], snapshot.revision, verified_at=snapshot.read_at)

    out = gather_page(tmp_paths)

    assert out.names == [ids[0], ids[2]]
    assert out.count == 2


def test_gather_page_limit_truncates(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 10)
    out = gather_page(tmp_paths, limit=3)
    assert out.names == ids[:3]
    assert out.count == 10
    assert out.next_cursor is not None


def test_gather_page_no_cursor_when_exhausted(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _make_sessions(hosts, 5)
    out = gather_page(tmp_paths, limit=10)
    assert out.next_cursor is None


def test_gather_page_after_cursor(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 6)
    first = gather_page(tmp_paths, limit=3)
    out = gather_page(tmp_paths, limit=3, after=first.next_cursor or "")
    assert out.names == ids[3:6]
    assert out.count == 6
    assert out.offset == 3
    assert out.next_cursor is None


def test_gather_page_full_walk(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 7)
    collected: list[str] = []
    cursor = ""
    while True:
        out = gather_page(tmp_paths, limit=3, after=cursor)
        collected.extend(out.names)
        if out.next_cursor is None:
            break
        cursor = out.next_cursor
    assert collected == ids


def test_gather_page_cursor_survives_a_session_being_mined_meanwhile(tmp_paths: Workspace, hosts: HostDirs) -> None:
    ids = _make_sessions(hosts, 6)
    first = gather_page(tmp_paths, limit=3)
    snapshot = tmp_paths.host_sessions_fs_provider().snapshot(SessionRef("claude", ids[2]))
    tmp_paths.mining_fs_provider().record("claude", ids[2], snapshot.revision, verified_at=snapshot.read_at)

    out = gather_page(tmp_paths, limit=3, after=first.next_cursor or "")

    assert out.names == ids[3:6]


def test_gather_page_rejects_a_malformed_cursor(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _make_sessions(hosts, 2)
    with pytest.raises(ValueError, match="invalid cursor"):
        gather_page(tmp_paths, after="not-a-cursor")


def test_gather_page_zero_limit_clamped(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _make_sessions(hosts, 3)
    out = gather_page(tmp_paths, limit=0)
    assert len(out.names) >= 1
    assert out.count == 3


def test_gather_page_200_sessions_payload_under_10kb(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _make_sessions(hosts, 200)

    out = gather_page(tmp_paths, limit=50)
    payload_bytes = len(json.dumps(out.model_dump()).encode())
    assert payload_bytes < 10_240, f"Payload too large: {payload_bytes} bytes"


@pytest.mark.parametrize(
    "args", [[], ["csp+https://github.com/alice/store#craft_11111111-1111-4111-8111-111111111111"]]
)
def test_cli_deprecate_requires_target_and_publication_precondition(tmp_paths: Workspace, args: list[str]) -> None:
    result = _runner.invoke(app, ["--workspace", str(tmp_paths.root), "craft", "deprecate", *args])

    assert result.exit_code == 2, result.output
    assert not (tmp_paths.root / "vault" / "config" / "servers.yml").exists()
