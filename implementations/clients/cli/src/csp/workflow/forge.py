"""Forge phase service: find the sessions still to mine and the craft hints in them."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import cast

from csp.ops.forge import VALID_HINT_TYPES as _VALID_HINT_TYPES
from csp.ops.sessions import session_hints
from csp.workflow.mining import pending_sessions
from csp.workflow.outputs import (
    CraftHintType,
    ForgeGatherOutput,
    ForgeHintItem,
    ForgeHintParseWarning,
    ForgeHintsOutput,
)
from csp.workspace import Workspace
from csp.workspace.providers.host_sessions_fs import (
    SessionChangedError,
    SessionSource,
    SessionUnavailableError,
)

__all__ = [
    "_DEFAULT_LIMIT",
    "gather_page",
    "hints_from_sessions",
]

_log = logging.getLogger(__name__)

_DEFAULT_LIMIT = 10


def hints_from_sessions(ws: Workspace, *, since: str = "", until: str = "") -> ForgeHintsOutput:
    """Scan the sessions still to mine for ⬣ Craft hint markers in assistant prose.

    Hints are ranked by:
    1. Sessions with the most hints (descending)
    2. Most recently modified session first among sessions with the same count

    ``since`` and ``until`` are inclusive ``YYYYMMDD`` bounds on the date a session was last modified (UTC).
    """
    sessions = ws.host_sessions_fs_provider()
    found: dict[str, list[ForgeHintItem]] = defaultdict(list)
    modified: dict[str, float] = {}
    parse_warnings: list[ForgeHintParseWarning] = []

    for source in pending_sessions(sessions, ws.mining_fs_provider()):
        day = datetime.fromtimestamp(source.modified, tz=timezone.utc).strftime("%Y%m%d")
        if (since and day < since) or (until and day > until):
            continue
        try:
            hints = session_hints(sessions.jsonl_text(sessions.snapshot(source.ref)))
        except (SessionChangedError, SessionUnavailableError, ValueError) as exc:
            _log.debug("not scanning %s: %s", source.ref.session_id, exc)
            continue
        session = source.ref.session_id
        for hint in hints:
            if hint.raw_type not in _VALID_HINT_TYPES:
                parse_warnings.append(ForgeHintParseWarning(session=session, description=hint.description))
            else:
                found[session].append(
                    ForgeHintItem(
                        session=session,
                        description=hint.description,
                        type=cast("CraftHintType", hint.craft_type),
                        when=hint.when,
                    )
                )
                modified[session] = source.modified

    ranked = sorted(found, key=lambda session: (len(found[session]), modified[session]), reverse=True)
    items = [item for session in ranked for item in found[session]]
    return ForgeHintsOutput(
        hints=items, parse_warnings=parse_warnings, hint_count=len(items), warning_count=len(parse_warnings)
    )


def gather_page(ws: Workspace, *, limit: int = _DEFAULT_LIMIT, after: str = "") -> ForgeGatherOutput:
    """The sessions still to mine, newest first, one page at a time.

    ``limit`` is clamped to >= 1. ``after`` is the ``next_cursor`` of the previous page: only sessions
    that sort after it are returned. ``count`` is the total still to mine, not the page size.
    """
    limit = max(1, limit)
    pending = pending_sessions(ws.host_sessions_fs_provider(), ws.mining_fs_provider())
    remaining = [source for source in pending if _position(source) > _parse_cursor(after)] if after else pending
    page = remaining[:limit]
    return ForgeGatherOutput(
        names=[source.ref.session_id for source in page],
        count=len(pending),
        offset=len(pending) - len(remaining),
        next_cursor=_cursor(page[-1]) if len(remaining) > limit else None,
    )


def _position(source: SessionSource) -> tuple[float, str, str]:
    return -source.modified, source.ref.host, source.ref.session_id


def _cursor(source: SessionSource) -> str:
    return f"{source.modified!r}~{source.ref.host}~{source.ref.session_id}"


def _parse_cursor(cursor: str) -> tuple[float, str, str]:
    modified, _, rest = cursor.partition("~")
    host, _, session_id = rest.partition("~")
    try:
        return -float(modified), host, session_id
    except ValueError:
        raise ValueError(f"invalid cursor {cursor!r}") from None
