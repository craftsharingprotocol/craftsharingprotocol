"""Forge hints are read from the sessions the hosts keep, until those sessions are mined."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from csp.workflow.forge import hints_from_sessions
from csp.workspace import Workspace
from csp.workspace.providers.host_sessions_fs import SessionRef
from tests.host_session_helpers import HostDirs, host_env, write_claude

HOUR = 3600
DAY = 24 * HOUR


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HostDirs:
    return host_env(monkeypatch, tmp_path)


def _hint_line(description: str, sig_type: str, when: str = "") -> str:
    """An assistant record whose prose holds a craft hint block."""
    body = f"⬣ Craft hint ─────\n{description}"
    if when:
        body += f"\n▸ when {when}"
    body += f"\n`# [{sig_type}]`"
    return json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": body}]}})


def _session(hosts: HostDirs, session_id: str, lines: list[str], *, age: float = HOUR) -> Path:
    return write_claude(hosts.projects, session_id, data=("\n".join(lines) + "\n").encode(), age=age, now=time.time())


def test_hints_single_session(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "one", [_hint_line("Use uv run for inline scripts", "technique")])
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 1
    assert out.hints[0].type == "technique"
    assert out.hints[0].session == "one"
    assert "uv run" in out.hints[0].description


def test_hints_multiple_blocks_in_one_response(tmp_paths: Workspace, hosts: HostDirs) -> None:
    message = (
        "⬣ Craft hint ─────\nUse a CLI when agent shell access and output filtering matter.\n"
        "▸ when choosing an agent integration\n─────\n\n"
        "⬣ Craft hint ─────\nUse sn-cli for ServiceNow instance queries.\n"
        "▸ when an agent needs ServiceNow data\n─────"
    )
    _session(
        hosts, "one", [json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": message}]}})]
    )

    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 2
    assert [hint.description for hint in out.hints] == [
        "Use a CLI when agent shell access and output filtering matter.",
        "Use sn-cli for ServiceNow instance queries.",
    ]


def test_hints_ignore_quoted_hints_in_user_messages(tmp_paths: Workspace, hosts: HostDirs) -> None:
    quoted = _hint_line("A quoted example", "technique").replace('"type": "assistant"', '"type": "user"')
    _session(hosts, "one", [quoted])

    assert hints_from_sessions(tmp_paths).hint_count == 0


def test_hints_multi_hint_session_ranked_first(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "a-one-hint", [_hint_line("Single hint", "insight")], age=3 * HOUR)
    _session(
        hosts,
        "b-two-hints",
        [_hint_line("First hint in B", "technique"), _hint_line("Second hint in B", "pattern")],
        age=2 * HOUR,
    )
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 3
    assert [hint.session for hint in out.hints] == ["b-two-hints", "b-two-hints", "a-one-hint"]


def test_hints_newest_session_first_among_equal_counts(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "older", [_hint_line("Older hint", "insight")], age=5 * HOUR)
    _session(hosts, "newer", [_hint_line("Newer hint", "insight")], age=2 * HOUR)

    assert [hint.session for hint in hints_from_sessions(tmp_paths).hints] == ["newer", "older"]


def test_hints_unknown_type_goes_to_warnings(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "one", [_hint_line("Unrecognized type hint", "custom-type")])
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 0
    assert out.warning_count == 1
    assert "Unrecognized type hint" in out.parse_warnings[0].description


def test_hints_explicit_unknown_type_in_hints(tmp_paths: Workspace, hosts: HostDirs) -> None:
    """A hint explicitly typed 'unknown' appears in hints, not warnings."""
    _session(hosts, "one", [_hint_line("Deliberately unknown type", "unknown")])
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 1
    assert out.hints[0].type == "unknown"
    assert out.warning_count == 0


def test_hints_with_when_context(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "one", [_hint_line("Deploy behind feature flag", "technique", "deploying to production")])
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 1
    assert "production" in out.hints[0].when


def test_hints_mined_sessions_excluded(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "done", [_hint_line("Should be excluded", "technique")])
    snapshot = tmp_paths.host_sessions_fs_provider().snapshot(SessionRef("claude", "done"))
    tmp_paths.mining_fs_provider().record("claude", "done", snapshot.revision, verified_at=snapshot.read_at)

    assert hints_from_sessions(tmp_paths).hint_count == 0


def test_hints_sessions_still_being_written_are_excluded(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "active", [_hint_line("Not yet", "technique")], age=60)

    assert hints_from_sessions(tmp_paths).hint_count == 0


def test_hints_date_range_filter_uses_the_last_modified_day(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(hosts, "old", [_hint_line("Old session hint", "technique")], age=5 * DAY)
    _session(hosts, "recent", [_hint_line("Recent session hint", "insight")], age=2 * HOUR)
    recent_day = (datetime.now(tz=timezone.utc) - timedelta(hours=2)).strftime("%Y%m%d")

    out = hints_from_sessions(tmp_paths, since=recent_day, until=recent_day)

    assert [hint.session for hint in out.hints] == ["recent"]


def test_hints_no_sessions_returns_empty(tmp_paths: Workspace, hosts: HostDirs) -> None:
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 0
    assert out.hints == []


def test_hints_session_with_no_hints_ignored(tmp_paths: Workspace, hosts: HostDirs) -> None:
    _session(
        hosts,
        "one",
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "Just a normal message without any markers."}]},
                }
            )
        ],
    )
    out = hints_from_sessions(tmp_paths)
    assert out.hint_count == 0
