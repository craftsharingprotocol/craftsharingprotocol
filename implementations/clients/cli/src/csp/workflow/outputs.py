"""Session workflow output models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

CraftHintType = Literal[
    "technique",
    "pattern",
    "insight",
    "workflow",
    "architecture",
    "failure",
    "context",
    "preference",
    "unknown",
]


class ForgeHintItem(BaseModel):
    """A single craft hint parsed from a session transcript."""

    model_config = ConfigDict(extra="forbid")

    session: str  # bare stem (no suffix)
    description: str
    type: CraftHintType
    when: str  # ▸ when context, empty string if not parsed


class ForgeHintParseWarning(BaseModel):
    """A craft hint skipped due to an unrecognized type (recorded as unknown)."""

    model_config = ConfigDict(extra="forbid")

    session: str  # bare stem (no suffix)
    description: str


class ForgeHintsOutput(BaseModel):
    """Output model for ``csp forge hints``.

    ``hints`` are ranked: sessions with the most hints first, then by
    session stem descending (newest first).
    ``parse_warnings`` lists hints that had an unrecognized type value.
    """

    model_config = ConfigDict(extra="forbid")

    hints: list[ForgeHintItem]
    parse_warnings: list[ForgeHintParseWarning] = []
    hint_count: int
    warning_count: int


class ForgeGatherOutput(BaseModel):
    """Purpose-built output model for ``csp forge gather``.

    ``names`` are session IDs, newest first. ``count`` is the total session
    count still to mine across all pages so callers can decide whether to
    paginate. ``next_cursor`` identifies the last session on the current page;
    pass it as ``after`` to fetch the next page, or ``null`` when exhausted.
    """

    model_config = ConfigDict(extra="forbid")

    names: list[str]
    count: int
    offset: int = 0
    next_cursor: str | None = None
