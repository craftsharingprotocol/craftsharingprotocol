"""Forge operations: assemble craft metadata and scan transcripts for hints.

Pure computation over protocol types and plain text. The caller resolves the
author identity, timestamp, and session text and passes them in; this module
touches no workspace state.
"""

from __future__ import annotations

import re
from typing import NamedTuple


class ParsedHint(NamedTuple):
    """A parsed Craft hint block from a session transcript.

    ``craft_type`` is normalized to one of ``VALID_HINT_TYPES`` or ``"unknown"``.
    ``raw_type`` is the original string from the source -- callers detect parse
    warnings by checking ``raw_type not in VALID_HINT_TYPES``.
    """

    description: str
    craft_type: str
    when: str
    raw_type: str


# Matches the ⬣ Craft hint header line (Unicode hexagon + dashes).
_HINT_HEADER_RE = re.compile(r"⬣\s*Craft hint\s*[─\-]+", re.IGNORECASE)
# Older hint format carried an explicit type as `# [type]` (backtick-wrapped or
# plain); the live prompt (craft-hint.md) has dropped this line since #484, so
# a hint with no type line is the normal case, not a parse failure.
_HINT_TYPE_RE = re.compile(r"`?#\s*\[([^\]]+)\]`?")
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"^<[^>]+>$")
# Capture ▸ when context; handles both plain and backtick-wrapped ▸ when
_HINT_WHEN_RE = re.compile(r"`?▸\s*when`?\s+(.+?)(?:`|$)", re.IGNORECASE)
# Closing dash bar (untyped format): the box-drawing dash run that ends the
# block. Restricted to the '─' glyph (not ASCII '-') so it can't fire on an
# ordinary markdown "---" thematic break in surrounding conversation text.
_HINT_FOOTER_RE = re.compile(r"`?─{4,}`?")
VALID_HINT_TYPES = {
    "technique",
    "pattern",
    "insight",
    "workflow",
    "architecture",
    "failure",
    "context",
    "preference",
    "unknown",
}


def parse_hint(body: str) -> ParsedHint | None:
    """Parse the body of a craft hint block (text after the ⬣ header line).

    Returns a ``ParsedHint`` or ``None`` if unparseable.
    """
    body = body.replace("\\`", "`").lstrip("`").strip()

    m = _HINT_TYPE_RE.search(body)
    if m:
        raw_type = m.group(1).strip()
        if _TEMPLATE_PLACEHOLDER_RE.match(raw_type):
            return None
        craft_type = raw_type if raw_type in VALID_HINT_TYPES else "unknown"
        body = body[: m.start()].strip()
    else:
        # Untyped hint (current prompt format): the closing dash bar plays the
        # same role `# [type]` used to -- it marks the end of the block, so
        # trailing transcript text past it doesn't get swept into `when`.
        raw_type = craft_type = "unknown"
        mf = _HINT_FOOTER_RE.search(body)
        if mf:
            body = body[: mf.start()].strip()

    when = ""
    m2 = _HINT_WHEN_RE.search(body)
    if m2:
        when = m2.group(1).strip()
        body = body[: m2.start()].strip()

    # Clean up backticks and trailing dashes/spaces from description
    description = re.sub(r"[`─\-]+$", "", body.strip("`").strip()).strip()
    if not description or _TEMPLATE_PLACEHOLDER_RE.match(description):
        return None

    return ParsedHint(description=description, craft_type=craft_type, when=when, raw_type=raw_type)


def extract_hints_from_text(text: str) -> list[ParsedHint]:
    """Extract all ⬣ Craft hint blocks from a text fragment.

    Accepts hints with or without a `# [type]` line; untyped hints (the
    current prompt format) get ``craft_type="unknown"``.
    """
    results: list[ParsedHint] = []
    parts = _HINT_HEADER_RE.split(text)
    # parts[0] is text before the first header; parts[1..] are bodies after each header
    for body in parts[1:]:
        parsed = parse_hint(body)
        if parsed is not None:
            results.append(parsed)
    return results
