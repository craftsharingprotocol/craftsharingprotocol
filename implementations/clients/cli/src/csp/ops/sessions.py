"""Pure session transforms: transcript text extraction and condensing.

All filesystem I/O lives in ``csp.workspace.providers.host_sessions_fs.HostSessionsFileSystemProvider``.
This module holds only string-in/string-out helpers used by the provider and by
search/forge code that needs to parse transcript fragments.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

from csp.io import dump_jsonl_line, parse_jsonl_line

if TYPE_CHECKING:
    from csp.ops.forge import ParsedHint

DEFAULT_SESSION_SEARCH_LIMIT = 20

# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------

_BASE64_RE = re.compile(r"^[A-Za-z0-9+/\-_]{40,}={0,2}$")
_READABLE_KEYS = {"text", "content", "message", "summary", "description", "title"}


def _looks_like_binary(s: str) -> bool:
    """Return True for base64 blobs, hashes, or other non-prose strings."""
    if len(s) < 20:
        return False
    if " " not in s and "\n" not in s and _BASE64_RE.match(s):
        return True
    if len(s) > 60 and " " not in s:
        return True
    return False


def extract_transcript_texts(line: str) -> Iterator[str]:
    """Yield human-readable text fragments from a session transcript entry."""
    obj = parse_jsonl_line(line)
    if obj is None:
        yield line
        return

    def _walk(node: object) -> Iterator[str]:
        if isinstance(node, str):
            if len(node) > 10 and not _looks_like_binary(node):
                yield node
        elif isinstance(node, list):
            for item in node:
                yield from _walk(item)
        elif isinstance(node, dict):
            for key in _READABLE_KEYS:
                if key in node:
                    yield from _walk(node[key])
            for key, val in node.items():
                if key not in _READABLE_KEYS:
                    yield from _walk(val)

    yield from _walk(obj)


@dataclass(frozen=True)
class SessionSearchMatch:
    lineno: int
    snippet: str


@dataclass
class SessionSearchFile:
    session: str
    path: str
    matches: list[SessionSearchMatch] = field(default_factory=list)
    overflow: int = 0


@dataclass
class SessionSearchReport:
    pattern: str
    files: list[SessionSearchFile] = field(default_factory=list)
    files_only: bool = False
    truncated: bool = False

    @property
    def total_matches(self) -> int:
        return sum(len(file.matches) + file.overflow for file in self.files)


def search_sessions(
    pattern: str,
    sessions: Iterable[tuple[str, str, str]],
    *,
    limit: int = DEFAULT_SESSION_SEARCH_LIMIT,
    files_only: bool = False,
) -> SessionSearchReport:
    """Match transcript text with a case-insensitive regex and bounded excerpts.

    Inputs are ``(session stem, JSONL text, display path)`` triples. Count one
    match per JSONL line, show five excerpts per session, and count remaining
    matching lines in ``overflow``. ``limit`` bounds matching sessions.
    """
    if not pattern or limit < 1:
        raise ValueError("Supply a nonempty pattern and a positive session limit")
    compiled = re.compile(pattern, re.IGNORECASE)
    report = SessionSearchReport(pattern=pattern, files_only=files_only)
    for stem, text, path in sessions:
        result = SessionSearchFile(session=stem, path=path)
        for lineno, raw in enumerate(text.split("\n"), 1):
            for fragment in extract_transcript_texts(raw):
                match = compiled.search(fragment)
                if match is None:
                    continue
                if len(report.files) == limit:
                    report.truncated = True
                    return report
                if files_only:
                    result.matches.append(SessionSearchMatch(lineno, ""))
                elif len(result.matches) < 5:
                    start = max(0, match.start() - 60)
                    end = min(len(fragment), match.end() + 60, start + 238)
                    snippet = fragment[start:end].replace("\n", " ").replace("\r", "")
                    snippet = ("…" if start else "") + snippet.strip() + ("…" if end < len(fragment) else "")
                    result.matches.append(SessionSearchMatch(lineno, snippet))
                else:
                    result.overflow += 1
                break
            if files_only and result.matches:
                break
        if result.matches:
            report.files.append(result)
    return report


@dataclass(frozen=True)
class SessionMessage:
    role: str
    timestamp: str
    text: str


def session_messages(text: str) -> list[SessionMessage]:
    """Read user and assistant turns from raw or condensed JSONL."""
    messages = []
    for line in text.split("\n"):
        entry = parse_jsonl_line(line)
        if entry is None or entry.get("type") not in {"user", "assistant"}:
            continue
        message = entry.get("message", entry)
        if not isinstance(message, dict):
            continue
        content = message.get("content", [])
        if isinstance(content, str):
            content = [{"text": content}]
        if not isinstance(content, list):
            continue
        fragments = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") == "thinking":
                continue
            value = block.get("text")
            if value is None:
                value = json.dumps(block, ensure_ascii=False)
            if isinstance(value, str) and value.strip():
                fragments.append(value)
        if fragments:
            messages.append(SessionMessage(entry["type"], str(entry.get("timestamp", "")), "\n".join(fragments)))
    return messages


def session_hints(text: str) -> list[ParsedHint]:
    """Parse only assistant prose, excluding quoted hints in tools or user messages."""
    from csp.ops.forge import extract_hints_from_text

    hints = []
    for line in text.split("\n"):
        entry = parse_jsonl_line(line)
        if entry is None or entry.get("type") != "assistant":
            continue
        message = entry.get("message", entry)
        content = message.get("content", []) if isinstance(message, dict) else []
        if isinstance(content, str):
            content = [{"text": content}]
        if isinstance(content, list):
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type", "text") == "text"
                    and isinstance(block.get("text"), str)
                ):
                    hints.extend(extract_hints_from_text(block["text"]))
    return hints


# ---------------------------------------------------------------------------
# Session condensing
# ---------------------------------------------------------------------------


def atif_to_jsonl(text: str) -> tuple[str, list[str]]:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid ATIF JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ValueError("ATIF document must be an object")
    schema_version = document.get("schema_version")
    if not isinstance(schema_version, str) or not schema_version.startswith("ATIF-v1."):
        raise ValueError(f"unsupported ATIF schema: {schema_version!r}")
    session_id = document.get("session_id")
    if not isinstance(session_id, str) or re.fullmatch(r"[A-Za-z0-9_-]+", session_id) is None:
        raise ValueError(f"invalid ATIF session_id: {session_id!r}")
    steps = document.get("steps")
    if not isinstance(steps, list):
        raise ValueError("ATIF steps must be an array")

    entries: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        source = step.get("source")
        if source not in {"user", "agent"}:
            continue
        timestamp = step.get("timestamp")
        message = step.get("message")
        content: list[dict[str, Any]] = []
        if isinstance(message, str) and message:
            content.append({"type": "text", "text": message})

        if source == "agent":
            tool_calls = step.get("tool_calls", [])
            if isinstance(tool_calls, list):
                for call in tool_calls:
                    if not isinstance(call, dict):
                        continue
                    name = call.get("function_name")
                    call_id = call.get("tool_call_id")
                    if not isinstance(name, str) or not name or not isinstance(call_id, str) or not call_id:
                        continue
                    arguments = call.get("arguments", {})
                    if not isinstance(arguments, dict):
                        arguments = {"value": arguments}
                    content.append({"type": "tool_use", "id": call_id, "name": name, "input": arguments})

        if content:
            entry: dict[str, Any] = {
                "type": "assistant" if source == "agent" else "user",
                "message": {"role": "assistant" if source == "agent" else "user", "content": content},
            }
            if isinstance(timestamp, str) and timestamp:
                entry["timestamp"] = timestamp
            entries.append(entry)

        if source == "agent":
            observation = step.get("observation")
            results = observation.get("results", []) if isinstance(observation, dict) else []
            tool_results = []
            if isinstance(results, list):
                for result in results:
                    if not isinstance(result, dict):
                        continue
                    call_id = result.get("source_call_id")
                    if not isinstance(call_id, str) or not call_id:
                        continue
                    tool_results.append(
                        {"type": "tool_result", "tool_use_id": call_id, "content": result.get("content", "")}
                    )
            if tool_results:
                entry = {"type": "user", "message": {"role": "user", "content": tool_results}}
                if isinstance(timestamp, str) and timestamp:
                    entry["timestamp"] = timestamp
                entries.append(entry)

    if not entries:
        raise ValueError("ATIF document contains no usable user or agent steps")
    return session_id, [dump_jsonl_line(entry) for entry in entries]


# Truncation threshold for long string values.
_TRUNC = 1000
_TRUNC_HALF = 500

# Tighter threshold for tool_result content (verbose by nature; reuse raw
# transcript via timestamp lookup if more context is needed).
_TRUNC_TOOL_RESULT = 400
_TRUNC_TOOL_RESULT_HALF = 200


def _trunc(s: object) -> object:
    """Truncate a string value longer than _TRUNC chars to first/last halves."""
    if isinstance(s, str) and len(s) > _TRUNC:
        return s[:_TRUNC_HALF] + " [...] " + s[-_TRUNC_HALF:]
    return s


def _trunc_tool_result(s: object) -> object:
    """Tighter truncation for tool_result content."""
    if isinstance(s, str) and len(s) > _TRUNC_TOOL_RESULT:
        return s[:_TRUNC_TOOL_RESULT_HALF] + " [...] " + s[-_TRUNC_TOOL_RESULT_HALF:]
    return s


_SCRUB_TAGS = (
    "system-reminder",
    "local-command-caveat",
    "local-command-stdout",
    "local-command-stderr",
    "command-name",
    "command-message",
    "command-args",
)
_SCRUB_RE = re.compile(r"<(?:" + "|".join(_SCRUB_TAGS) + r")>[\s\S]*?</(?:" + "|".join(_SCRUB_TAGS) + r")>")


# Trailer lines added by the harness to Bash output that carry no signal.
_BASH_TRAILER_RE = re.compile(r"\nShell cwd was reset to [^\n]*", re.M)


def _scrub(text: str) -> str:
    text = _SCRUB_RE.sub("", text)
    text = _BASH_TRAILER_RE.sub("", text)
    return text


# Boilerplate user messages we drop entirely (after scrub + strip).
_BOILERPLATE_RES = (
    re.compile(r"^\[Image: source: [^\]]+\]$"),  # image-companion dupe
    re.compile(r"^The file .+ has been updated(?: successfully)?\..*$", re.S),
    re.compile(r"^\(Bash completed with no output\)$"),
    re.compile(r"^The user doesn't want to proceed with this tool use\..*", re.S),
    re.compile(r"^\[Request interrupted by user[^\]]*\]$"),
)


def _is_boilerplate(text: str) -> bool:
    s = text.strip()
    return any(rx.match(s) for rx in _BOILERPLATE_RES)


# Strip the macOS home prefix "/Users/<name>/" from absolute paths in the
# transcript to reduce noise and avoid leaking the user's home directory.
_HOME_PREFIX_RE = re.compile(r"/Users/[^/\s\"']+/")


def _strip_home_prefix(text: str) -> str:
    return _HOME_PREFIX_RE.sub("", text)


def _strip_image_data(block: dict[str, Any]) -> dict[str, Any]:
    """Drop base64 ``data`` from image blocks; keep media_type for context."""
    if block.get("type") != "image":
        return block
    src = block.get("source")
    if isinstance(src, dict):
        src = {k: v for k, v in src.items() if k not in ("data", "type")}
        block = {**block, "source": src}
    return block


# Tools whose inputs receive special truncation treatment.
_TRUNCATE_INPUT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "Bash", "ExitPlanMode"})


def _condense_tool_use_input(name: str, inp: object) -> object:
    """Apply per-tool input truncation."""
    if not isinstance(inp, dict):
        return inp
    inp = dict(inp)
    if name == "ExitPlanMode":
        inp.pop("allowedPrompts", None)
        if "plan" in inp:
            inp["plan"] = _trunc(inp["plan"])
    elif name in ("Write", "Edit", "MultiEdit"):
        inp.pop("file_path", None)
        if "content" in inp:
            inp["content"] = _trunc_tool_result(inp["content"])
        if "new_string" in inp:
            inp["new_string"] = _trunc_tool_result(inp["new_string"])
        if "old_string" in inp:
            inp["old_string"] = _trunc_tool_result(inp["old_string"])
    elif name == "Bash":
        if "command" in inp:
            inp["command"] = _trunc_tool_result(inp["command"])
    return inp


def _condense_assistant_content(content: object) -> list[dict]:  # type: ignore[type-arg]
    """Flatten and clean assistant message content array."""
    if not isinstance(content, list):
        return []
    out = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type", "")
        if btype == "thinking":
            continue
        if btype == "tool_use":
            name = block.get("name", "")
            inp = block.get("input", {})
            if name in _TRUNCATE_INPUT_TOOLS:
                inp = _condense_tool_use_input(name, inp)
            if isinstance(inp, dict) and "description" in inp:
                inp = {k: v for k, v in inp.items() if k != "description"}
            out.append({"name": name, "input": inp})
        elif btype == "text":
            text = _scrub(block.get("text", ""))
            if text.strip():
                out.append({"text": text})
        else:
            out.append(_strip_image_data(block))
    return out


def _condense_user_content(content: object) -> list[dict]:  # type: ignore[type-arg]
    """Flatten and clean user message content array."""
    if isinstance(content, str):
        text = _scrub(content)
        if not text.strip() or _is_boilerplate(text):
            return []
        return [{"text": text}]
    if not isinstance(content, list):
        return []
    out = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type", "")
        if btype == "tool_result":
            raw = block.get("content", "")
            if isinstance(raw, str):
                raw = _scrub(raw)
                if not raw.strip() or _is_boilerplate(raw):
                    continue
                raw = _trunc_tool_result(raw)
                out.append({"content": raw})
            elif isinstance(raw, list):
                cleaned = []
                for item in raw:
                    if isinstance(item, dict) and item.get("type") == "text":
                        t = _scrub(item.get("text", ""))
                        if not t.strip() or _is_boilerplate(t):
                            continue
                        cleaned.append({"text": _trunc_tool_result(t)})
                    elif isinstance(item, dict) and item.get("type") == "image":
                        # Drop image-only tool_result payloads (Read of a PNG).
                        continue
                    elif isinstance(item, dict):
                        cleaned.append(_strip_image_data(item))
                    else:
                        cleaned.append(item)
                if cleaned:
                    out.append({"content": cleaned})
            else:
                out.append({"content": raw})
        elif btype == "text":
            text = _scrub(block.get("text", ""))
            if not text.strip() or _is_boilerplate(text):
                continue
            out.append({"text": text})
        else:
            out.append(_strip_image_data(block))
    return out


def _condense_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Condense a single transcript entry.  Returns None to drop the entry.

    Only ``user`` and ``assistant`` entries are retained, and each is
    reduced to ``{type, timestamp, content}``.
    """
    etype = entry.get("type", "")
    if etype not in ("user", "assistant"):
        return None

    timestamp = entry.get("timestamp")

    if etype == "assistant":
        raw_content = entry.get("message", {})
        if isinstance(raw_content, dict):
            raw_content = raw_content.get("content", [])
        content = _condense_assistant_content(raw_content)
    else:
        msg = entry.get("message", {})
        if isinstance(msg, dict):
            raw_content = msg.get("content", [])
        else:
            raw_content = msg
        content = _condense_user_content(raw_content)

    if not content:
        return None

    out: dict[str, Any] = {"type": etype, "content": content}
    if timestamp is not None:
        out["timestamp"] = timestamp
    return out


def condense_text(raw_lines: list[str]) -> list[str]:
    """Return the condensed JSON-string lines for a raw session transcript.

    Drops noise entry types, strips irrelevant fields, and truncates long
    string values. Returns an empty list when every entry is dropped.

    Pure transformation: no I/O. Used by ``HostSessionsFileSystemProvider``.
    """
    out_lines: list[str] = []
    for raw in raw_lines:
        if not raw.strip():
            continue
        entry = parse_jsonl_line(raw)
        if entry is None:
            continue
        condensed = _condense_entry(entry)
        if condensed is not None:
            out_lines.append(_strip_home_prefix(dump_jsonl_line(condensed)))
    return out_lines
