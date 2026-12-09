"""Pure session extraction, condensation, and transcript conversion.

Filesystem I/O for sessions is exercised in test_host_sessions_fs.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.ops.sessions import (
    atif_to_jsonl,
    condense_text,
    extract_transcript_texts,
)


def test_extract_plain_string_line() -> None:
    """A non-JSON line is yielded as-is."""
    results = list(extract_transcript_texts("hello world this is plain text"))
    assert results == ["hello world this is plain text"]


def test_extract_skips_short_strings() -> None:
    """Strings shorter than 11 chars are skipped."""
    line = json.dumps({"text": "short"})
    results = list(extract_transcript_texts(line))
    assert results == []


def test_extract_text_key() -> None:
    long = "this is a long enough message to pass the filter"
    line = json.dumps({"text": long})
    results = list(extract_transcript_texts(line))
    assert long in results


def test_extract_nested_content() -> None:
    long = "nested content value that is long enough to pass"
    line = json.dumps({"outer": {"content": long}})
    results = list(extract_transcript_texts(line))
    assert long in results


def test_extract_skips_base64_blob() -> None:
    blob = "A" * 60  # no spaces, looks binary
    line = json.dumps({"text": blob})
    results = list(extract_transcript_texts(line))
    assert blob not in results


def test_extract_list_of_strings() -> None:
    long_a = "first long string value that passes the length check"
    long_b = "second long string value that also passes the length check"
    line = json.dumps({"content": [long_a, long_b]})
    results = list(extract_transcript_texts(line))
    assert long_a in results
    assert long_b in results


def _make_entry(**kwargs: object) -> str:
    return json.dumps(kwargs)


def test_condense_drops_noise_types() -> None:
    raw = [
        _make_entry(type="progress", text="loading"),
        _make_entry(type="user", message={"content": [{"type": "text", "text": "hello world"}]}),
    ]
    out = condense_text(raw)
    assert len(out) == 1
    assert json.loads(out[0])["type"] == "user"


def test_condense_strips_noise_fields() -> None:
    raw = [
        _make_entry(
            type="user",
            uuid="abc",
            timestamp="2026-01-01",
            cwd="/home",
            message={"content": [{"type": "text", "text": "keep this message"}]},
        )
    ]
    out = condense_text(raw)
    entry = json.loads(out[0])
    assert set(entry.keys()) == {"type", "content", "timestamp"}
    assert entry["timestamp"] == "2026-01-01"


def test_condense_truncates_tool_result_content() -> None:
    long_text = "x" * 1200
    raw = [
        _make_entry(
            type="user",
            message={"content": [{"type": "tool_result", "content": long_text}]},
        )
    ]
    out = condense_text(raw)
    entry = json.loads(out[0])
    content_text = entry["content"][0]["content"]
    assert "[...]" in content_text
    assert len(content_text) < 1200


def test_condense_strips_system_reminders() -> None:
    text_with_reminder = "before<system-reminder>secret</system-reminder>after"
    raw = [
        _make_entry(
            type="user",
            message={"content": [{"type": "tool_result", "content": text_with_reminder}]},
        )
    ]
    out = condense_text(raw)
    entry = json.loads(out[0])
    content = entry["content"][0]["content"]
    assert "secret" not in content
    assert "before" in content
    assert "after" in content


def test_condense_returns_empty_on_all_noise() -> None:
    raw = [_make_entry(type="progress", text="loading")]
    assert condense_text(raw) == []


def test_condense_assistant_drops_thinking() -> None:
    raw = [
        _make_entry(
            type="assistant",
            message={
                "content": [
                    {"type": "thinking", "thinking": "internal thoughts"},
                    {"type": "text", "text": "visible response"},
                ]
            },
        )
    ]
    out = condense_text(raw)
    entry = json.loads(out[0])
    assert len(entry["content"]) == 1
    assert entry["content"][0] == {"text": "visible response"}


def test_condense_bash_tool_input_truncated() -> None:
    long_cmd = "echo " + "x" * 1100
    raw = [
        _make_entry(
            type="assistant",
            message={
                "content": [
                    {"type": "tool_use", "name": "Bash", "input": {"command": long_cmd}},
                ]
            },
        )
    ]
    out = condense_text(raw)
    entry = json.loads(out[0])
    assert "[...]" in entry["content"][0]["input"]["command"]


def test_atif_to_jsonl_converts_messages_tools_and_observations() -> None:
    atif = {
        "schema_version": "ATIF-v1.7",
        "session_id": "brisk-otter",
        "agent": {},
        "steps": [
            {"step_id": 1, "timestamp": "2026-09-02T20:00:00Z", "source": "system", "message": "rules"},
            {"step_id": 2, "timestamp": "2026-09-02T20:00:01Z", "source": "user", "message": "find it"},
            {
                "step_id": 3,
                "timestamp": "2026-09-02T20:00:02Z",
                "source": "agent",
                "message": "checking",
                "tool_calls": [
                    {
                        "tool_call_id": "call-1",
                        "function_name": "read",
                        "arguments": {"file_path": "/workspace/a"},
                    }
                ],
                "observation": {"results": [{"source_call_id": "call-1", "content": "file body"}]},
            },
        ],
        "final_metrics": {},
    }

    session_id, lines = atif_to_jsonl(json.dumps(atif))
    entries = [json.loads(line) for line in lines]

    assert session_id == "brisk-otter"
    assert [entry["type"] for entry in entries] == ["user", "assistant", "user"]
    assert entries[0]["message"]["content"] == [{"type": "text", "text": "find it"}]
    assert entries[1]["message"]["content"] == [
        {"type": "text", "text": "checking"},
        {"type": "tool_use", "id": "call-1", "name": "read", "input": {"file_path": "/workspace/a"}},
    ]
    assert entries[2]["message"]["content"] == [
        {"type": "tool_result", "tool_use_id": "call-1", "content": "file body"}
    ]
    assert all(entry["timestamp"] for entry in entries)


def test_atif_to_jsonl_rejects_invalid_documents() -> None:
    invalid = [
        "not json",
        json.dumps([]),
        json.dumps({"schema_version": "other", "session_id": "s", "steps": []}),
        json.dumps({"schema_version": "ATIF-v1.7", "session_id": "", "steps": []}),
        json.dumps({"schema_version": "ATIF-v1.7", "session_id": "session*", "steps": []}),
        json.dumps({"schema_version": "ATIF-v1.7", "session_id": "s", "steps": []}),
    ]

    for text in invalid:
        with pytest.raises(ValueError):
            atif_to_jsonl(text)


def test_atif_fixture_round_trips_a_full_session() -> None:
    """Parse a whole ATIF document rather than a hand-built minimal one.

    The other ATIF tests construct their documents inline, so they assert
    against our idea of the format. This fixture carries every field a real
    ATIF-v1.7 export has, including the ones CSP ignores, so a schema change
    that breaks ingestion shows up here instead of in production.
    """
    fixture = Path(__file__).parents[1] / "fixtures" / "atif_v1_session.json"
    session_id, lines = atif_to_jsonl(fixture.read_text(encoding="utf-8"))

    assert session_id == "fixture-atif-session"
    entries = [json.loads(line) for line in lines]

    # Seven steps in, six out: the `system` step is not part of the transcript.
    assert len(entries) == 6
    assert "System preamble" not in "".join(lines)

    kinds = [entry["type"] for entry in entries]
    assert kinds[0] == "user"
    assert kinds[1] == "assistant"

    def blocks(entry: dict) -> list[dict]:
        return entry["message"]["content"]

    # A tool call becomes a tool_use block keyed by its ATIF tool_call_id.
    first_call = next(b for b in blocks(entries[1]) if b["type"] == "tool_use")
    assert (first_call["id"], first_call["name"]) == ("call_fixture_0001", "exec")
    assert first_call["input"]["command"] == "csp --version"

    # Its observation becomes a tool_result pointing back at that id.
    result = next(b for b in blocks(entries[2]) if b["type"] == "tool_result")
    assert result["tool_use_id"] == "call_fixture_0001"

    # A step carrying two calls keeps both, in order.
    multi = [b["id"] for b in blocks(entries[3]) if b["type"] == "tool_use"]
    assert multi == ["call_fixture_0002", "call_fixture_0003"]

    # reasoning_content is not a message and must not be folded into one.
    assert "Reasoning that is not part" not in "".join(lines)
