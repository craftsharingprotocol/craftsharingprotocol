"""Locate the start of the current turn in a raw Claude Code transcript."""

from __future__ import annotations

from datetime import datetime, timezone

from csp.io import parse_jsonl_line

_AT_FORMAT = "%Y-%m-%dT%H:%M:%S"


def last_prompt_at(transcript_text: str) -> str | None:
    """Return when the user's latest prompt was sent, or ``None`` if there is none.

    A prompt is a non-sidechain ``user`` entry carrying a ``text`` block. Tool
    results are also ``type: "user"`` entries but carry only ``tool_result``
    blocks, and a Stop-hook continuation adds no user entry at all, so neither
    moves the boundary. The result is truncated to whole seconds in UTC so it
    compares as a plain string against a usage record's ``at``.
    """
    latest: str | None = None
    for raw in transcript_text.splitlines():
        entry = parse_jsonl_line(raw)
        if entry is None or entry.get("type") != "user" or entry.get("isSidechain"):
            continue
        content = (entry.get("message") or {}).get("content")
        if not _has_text(content):
            continue
        stamped = _truncate(entry.get("timestamp"))
        if stamped is not None:
            latest = stamped
    return latest


def _has_text(content: object) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(isinstance(block, dict) and block.get("type") == "text" for block in content)
    return False


def _truncate(timestamp: object) -> str | None:
    if not isinstance(timestamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime(_AT_FORMAT)
