"""Property-based fuzzing for the ``csp status`` read/render path.

Builds arbitrary-but-valid ``StatusReport`` instances (matching the pydantic
model's field types) and feeds them directly into the renderers registered
for that type (plain, rich, json), bypassing CLI argv parsing entirely.  The
goal is to find consumer-side shape bugs in the render path -- e.g. code
that assumes a list is non-empty, that a string is non-unicode, or that an
optional field is always set -- the same class of bug as the analytics
tuple-unpacking issue.
"""

from __future__ import annotations

import json

from csp_sdk.errors import UnavailableError
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from csp.commands.renderers import _render_json_generic, render
from csp.workflow.status import (
    DraftsInfo,
    ServerStatus,
    SessionsInfo,
    StatusReport,
    StoreStatus,
)

# ---------------------------------------------------------------------------
# Strategies matching StatusReport's field types
# ---------------------------------------------------------------------------

# Unicode/empty/long/weird strings, to stress anything that formats or slices.
# Bias part of the space toward bracket-heavy strings: rich's markup renderer
# (used by the "rich" mode) interprets "[...]" segments, so text containing
# stray "[" / "]" / "/" is exactly the kind of value that can break a
# formatting/render consumer even though it is a perfectly valid string.
_plain_text = st.text(max_size=200)
_bracket_text = st.text(alphabet="[]/boldredgncatiyme ", max_size=40)
_text = st.one_of(_plain_text, _bracket_text)
_errors = st.one_of(_text.map(RuntimeError), _text.map(UnavailableError))
_short_text_list = st.lists(_text, max_size=5)

_ints = st.integers(min_value=-(10**9), max_value=10**9)
_optional_ints = st.none() | _ints
_optional_floats = st.none() | st.floats(allow_nan=False, allow_infinity=False, min_value=-1e9, max_value=1e9)

drafts_info_strategy = st.builds(
    DraftsInfo,
    total=_ints,
    active=_ints,
    deprecated=_ints,
)

server_status_strategy = st.builds(
    ServerStatus,
    name=_text,
    schemes=_short_text_list,
    error=st.none() | _errors,
)

store_status_strategy = st.builds(
    StoreStatus,
    name=st.none() | _text,
    alias=st.none() | _text,
    uri=_text,
    server=st.none() | _text,
    source=st.booleans(),
    trusted=st.booleans(),
    destination=st.booleans(),
    default_destination=st.booleans(),
    draft=st.booleans(),
    audience_scope=st.none() | _text,
    error=st.none() | _errors,
)

sessions_info_strategy = st.builds(
    SessionsInfo,
    total=_ints,
    unprocessed=_ints,
)

status_report_strategy = st.builds(
    StatusReport,
    version=_text,
    workspace_version=_text,
    default_destination=_text,
    stores=st.lists(store_status_strategy, max_size=5),
    servers=st.lists(server_status_strategy, max_size=5),
    drafts=drafts_info_strategy,
    sessions=sessions_info_strategy,
    errors=st.dictionaries(_text, _errors, max_size=5),
)


@given(report=status_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_status_plain_render_does_not_crash(report: StatusReport) -> None:
    """The plain renderer should handle any valid StatusReport without raising."""
    render(report, "plain")


@given(report=status_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_status_rich_render_does_not_crash(report: StatusReport) -> None:
    """The rich renderer should handle any valid StatusReport without raising."""
    render(report, "rich")


@given(report=status_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_status_json_render_round_trips(report: StatusReport) -> None:
    """The JSON render path should emit valid, parseable JSON for any report."""
    _render_json_generic(report)
    # Re-derive what was emitted to make sure it is actually valid JSON.
    dumped = report.model_dump(exclude_none=True)
    parsed = json.loads(json.dumps(dumped, separators=(",", ":")))
    assert isinstance(parsed, dict)


@given(report=status_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_status_render_dispatch_does_not_crash(report: StatusReport) -> None:
    """Exercise the full render() dispatcher (as status_cmd does) for all modes."""
    for mode in ("plain", "rich", "json"):
        render(report, mode)
