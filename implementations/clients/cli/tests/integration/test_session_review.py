"""Revision-bound extraction review through the session CLI, over the sessions the hosts keep."""

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from tests.config_helpers import is_bookkeeping
from tests.host_session_helpers import ATIF_SESSION_ID, HostDirs, host_env, write_claude, write_devin

HOUR = 3600


def entry(text, role="assistant", timestamp="2026-11-05T12:00:00Z", **extra):
    return (
        json.dumps(
            {"type": role, "timestamp": timestamp, "message": {"content": [{"type": "text", "text": text}]}, **extra}
        )
        + "\n"
    )


def invoke(root, *args, output="json"):
    return CliRunner().invoke(app, ["--workspace", str(root), "--output", output, "sessions", *args])


@pytest.fixture
def hosts(tmp_path, monkeypatch) -> HostDirs:
    return host_env(monkeypatch, tmp_path)


def session(hosts: HostDirs, session_id="session-example", text=None, *, age=HOUR) -> Path:
    data = (text if text is not None else entry("Reviewed conversation")).encode()
    return write_claude(hosts.projects, session_id, data=data, age=age, now=time.time())


def age_checkpoint(root: Path, host: str, session_id: str, seconds: float) -> None:
    """Make a checkpoint look *seconds* old, as it would after that much time has passed."""
    path = root / "vault" / "data" / "mining" / host / f"{session_id}.json"
    record = json.loads(path.read_text())
    for key in ("mined_at", "verified_at"):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))
        record[key] = stamp
    path.write_text(json.dumps(record))


def test_cli_read_review_resume_and_stale_mark(tmp_path, hosts):
    path = session(hosts)
    initial_files = sorted(hosts.projects.rglob("*"))
    listed = invoke(tmp_path, "list", "--unprocessed")
    assert listed.exit_code == 0, listed.output
    summary = json.loads(listed.stdout)["sessions"][0]
    shown = invoke(tmp_path, "show", path.stem)
    assert shown.exit_code == 0, shown.output
    report = json.loads(shown.stdout)
    assert report["revision"] == summary["revision"]
    assert report["host"] == "claude"
    assert report["messages"][0]["text"] == "Reviewed conversation"
    assert sorted(hosts.projects.rglob("*")) == initial_files
    assert not (tmp_path / "vault" / "sessions").exists()
    marked = invoke(tmp_path, "mark-processed", path.stem, "--revision", report["revision"])
    assert marked.exit_code == 0, marked.output
    assert json.loads(invoke(tmp_path, "list", "--unprocessed").stdout)["sessions"] == []
    assert json.loads(invoke(tmp_path, "list").stdout)["sessions"][0]["processed"] is True
    assert invoke(tmp_path, "search", "Reviewed", "--unprocessed").exit_code == 1

    age_checkpoint(tmp_path, "claude", path.stem, 2 * HOUR)
    path.write_text(path.read_text() + entry("New resumed material", timestamp="2026-11-05T13:00:00Z"))
    os.utime(path, (time.time() - HOUR, time.time() - HOUR))
    stale = invoke(tmp_path, "mark-processed", path.stem, "--revision", report["revision"])
    assert stale.exit_code == 1
    assert "changed since review" in stale.output
    assert len(json.loads(invoke(tmp_path, "list", "--unprocessed").stdout)["sessions"]) == 1
    assert invoke(tmp_path, "search", "resumed", "--unprocessed").exit_code == 0


def test_a_session_still_being_written_is_listed_but_not_unprocessed(tmp_path, hosts):
    path = session(hosts, age=60)

    assert json.loads(invoke(tmp_path, "list", "--unprocessed").stdout)["sessions"] == []
    assert [row["session"] for row in json.loads(invoke(tmp_path, "list").stdout)["sessions"]] == [path.stem]


@pytest.mark.parametrize("output", ["plain", "rich", "json"])
def test_same_parsed_hints_and_readable_conversation(tmp_path, hosts, output):
    hint = "⬣ Craft hint ─────\nReuse the parser at the domain boundary.\n────────────────"
    path = session(
        hosts,
        text=entry(hint, "user", cwd="/work/example")
        + entry(hint)
        + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"text": hint}}]}})
        + "\n",
    )
    listed = invoke(tmp_path, "list", "--has-hints", output=output)
    shown = invoke(tmp_path, "show", path.stem, "--hints", output=output)
    assert listed.exit_code == shown.exit_code == 0
    if output == "json":
        summary = json.loads(listed.stdout)["sessions"][0]
        detail = json.loads(shown.stdout)
        assert summary["hint_count"] == len(detail["hints"]) == 1
        assert summary["working_directory"] == "/work/example"
    else:
        assert "hints=1" in listed.stdout
        assert "Reuse the parser" in shown.stdout


def test_newest_first_limit_and_ambiguous_id(tmp_path, hosts):
    older = session(hosts, "same-a", entry("Older"), age=3 * HOUR)
    newer = session(hosts, "same-b", entry("Newer"), age=HOUR)
    rows = json.loads(invoke(tmp_path, "list", "--limit", "1").stdout)["sessions"]
    assert rows[0]["session"] == newer.stem
    assert invoke(tmp_path, "show", "same").exit_code == 1
    assert "Ambiguous" in invoke(tmp_path, "show", "same").output
    assert invoke(tmp_path, "show", older.stem).exit_code == 0
    assert invoke(tmp_path, "show", newer.stem).exit_code == 0
    assert invoke(tmp_path, "list", "--limit", "0").exit_code == 2
    assert invoke(tmp_path, "mark-processed", older.stem).exit_code == 2


def test_empty_and_missing_sessions(tmp_path, hosts):
    assert json.loads(invoke(tmp_path, "list").stdout) == {"sessions": [], "truncated": False}
    assert invoke(tmp_path, "show", "missing").exit_code == 1
    path = session(hosts, "empty-one", "")
    session(hosts, "readable-one", entry("Readable"))
    empty = invoke(tmp_path, "show", path.stem)
    assert empty.exit_code == 1
    assert "no readable conversation" in empty.output
    assert [row["session"] for row in json.loads(invoke(tmp_path, "list").stdout)["sessions"]] == ["readable-one"]


def test_unicode_jsonl_content_and_truncation(tmp_path, hosts):
    text = "Readable conversation\u0085with separators"
    first = session(hosts, text=json.dumps({"type": "user", "message": {"content": text}}, ensure_ascii=False) + "\n")
    session(hosts, "other-session", age=2 * HOUR)
    result = json.loads(invoke(tmp_path, "show", first.stem).stdout)
    assert result["messages"][0]["text"] == text
    assert json.loads(invoke(tmp_path, "list", "--limit", "1").stdout)["truncated"] is True


def test_a_devin_export_is_listed_shown_and_marked(tmp_path, hosts):
    write_devin(hosts.agent_logs, age=HOUR, now=time.time())

    rows = json.loads(invoke(tmp_path, "list", "--unprocessed").stdout)["sessions"]
    assert [(row["host"], row["session"]) for row in rows] == [("devin", ATIF_SESSION_ID)]
    shown = json.loads(invoke(tmp_path, "show", ATIF_SESSION_ID).stdout)
    assert shown["messages"]
    marked = invoke(tmp_path, "mark-processed", ATIF_SESSION_ID, "--revision", shown["revision"])
    assert marked.exit_code == 0, marked.output
    assert json.loads(invoke(tmp_path, "list", "--unprocessed").stdout)["sessions"] == []
    assert (tmp_path / "vault" / "data" / "mining" / "devin" / f"{ATIF_SESSION_ID}.json").is_file()


def test_nothing_is_written_beside_the_checkpoints(tmp_path, hosts):
    path = session(hosts)
    revision = json.loads(invoke(tmp_path, "show", path.stem).stdout)["revision"]
    invoke(tmp_path, "mark-processed", path.stem, "--revision", revision)

    written = [
        item
        for item in tmp_path.rglob("*")
        if item.is_file() and tmp_path / "host" not in item.parents and not is_bookkeeping(tmp_path, item)
    ]

    assert written == [tmp_path / "vault" / "data" / "mining" / "claude" / f"{path.stem}.json"]


def test_show_gives_the_extractor_the_condensed_conversation_not_the_tool_payloads(tmp_path, hosts):
    payload = "x" * 200_000
    tool_result = json.dumps(
        {
            "type": "user",
            "timestamp": "2026-11-05T12:00:02Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": payload}]},
        }
    )
    text = (
        entry("How do I retry safely?", role="user", timestamp="2026-11-05T12:00:00Z")
        + entry("Use backoff with jitter.", timestamp="2026-11-05T12:00:01Z")
        + tool_result
        + "\n"
    )
    path = session(hosts, text=text)

    shown = invoke(tmp_path, "show", path.stem)

    assert shown.exit_code == 0, shown.output
    messages = json.loads(shown.stdout)["messages"]
    assert [m["text"] for m in messages][:2] == ["How do I retry safely?", "Use backoff with jitter."]
    assert sum(len(m["text"]) for m in messages) < len(text) // 10
    assert payload not in shown.stdout
