"""Display helpers for unaudited discovery text."""

from __future__ import annotations

import json
import unicodedata

# Characters that render as nothing but are not in the Unicode "Cf" (format)
# category, so the category check below misses them. Classified as a letter or
# a symbol instead.
_INVISIBLE_LETTERS = frozenset(
    (
        "ᅟ",  # HANGUL CHOSEONG FILLER
        "ᅠ",  # HANGUL JUNGSEONG FILLER
        "ㅤ",  # HANGUL FILLER
        "ﾠ",  # HALFWIDTH HANGUL FILLER
        "⠀",  # BRAILLE PATTERN BLANK
    )
)

DISCOVERY_TEXT_MAX_LENGTH = 1024
# Control, format, surrogate, and line or paragraph separator characters.
_UNTRUSTED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def untrusted_text(value: str, limit: int = DISCOVERY_TEXT_MAX_LENGTH) -> str:
    """Bound unaudited display text and remove control, format, and surrogate characters."""
    clean = "".join(
        char
        for char in value
        if unicodedata.category(char) not in _UNTRUSTED_CATEGORIES and char not in _INVISIBLE_LETTERS
    )
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def quoted_untrusted_text(value: str, limit: int = DISCOVERY_TEXT_MAX_LENGTH) -> str:
    """Present unaudited text as a bounded, single-line JSON string literal.

    This is a presentation protection against display spoofing and ambiguity. An agent can
    still read quoted prose as instructions, so it is not an instruction boundary.
    """
    return json.dumps(untrusted_text(value, limit), ensure_ascii=False)


def discovery_store_search(document: dict) -> dict:
    """Format store search output with each match's label and excerpt sanitized.

    Candidate store URIs are left unchanged.
    """
    hits = []
    for hit in document["hits"]:
        match = hit.get("match")
        if isinstance(match, dict):
            hit = {
                **hit,
                "match": {
                    key: untrusted_text(value) if isinstance(value, str) else value for key, value in match.items()
                },
            }
        hits.append(hit)
    return {"hits": hits}


def discovery_metadata(document: dict) -> dict:
    """Return a copy of *document* with its known free-text display fields sanitized.

    Fields not named here pass through unchanged, so a new free-text field must be added to this list.
    """
    result = dict(document)
    for key in ("name", "description", "guidelines", "summary", "reason"):
        if isinstance(result.get(key), str):
            result[key] = untrusted_text(result[key])
    for key in ("applicability_contexts", "exclusion_contexts", "tags", "authors"):
        if isinstance(result.get(key), list):
            result[key] = [untrusted_text(value) for value in result[key]]
    if isinstance(result.get("deprecated"), dict):
        result["deprecated"] = discovery_metadata(result["deprecated"])
    if isinstance(result.get("curator"), dict):
        result["curator"] = discovery_metadata(result["curator"])
    return result
