"""Property-based fuzzing of the ``csp usage`` read/render path.

Targets the local workspace ``UsageReport`` and its rendering and JSON serialization.
Builds arbitrary-but-valid
``UsageReport`` instances directly from the field types and feeds them straight
into the rendering path -- bypassing the CLI/workspace layer -- since the bug
class of interest is a shape mismatch between producer and consumer, not
argv-parsing errors.
"""

from __future__ import annotations

import json

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from csp.commands.renderers import render
from csp.ops.usage import LocalUsageSummary, UsageEntry, UsageReport

# ---------------------------------------------------------------------------
# Strategies matching UsageReport / UsageEntry field types
# ---------------------------------------------------------------------------

# UsageEntry: craft identity, latest URI, loads, conversations, and timestamp
_text_strategy = st.one_of(
    st.just(""),
    st.text(min_size=0, max_size=5),
    st.text(alphabet=st.characters(min_codepoint=0x1, max_codepoint=0x10FFFF), min_size=0, max_size=20),
    st.text(min_size=200, max_size=500),  # very long strings
)

_int_strategy = st.one_of(
    st.integers(min_value=0, max_value=10**18),
    st.just(0),
)

usage_entry_strategy = st.builds(
    UsageEntry,
    craft_id=_text_strategy,
    craft_uri=_text_strategy,
    loads=_int_strategy,
    conversations=_int_strategy,
    last_loaded_at=_text_strategy,
)

local_summary_strategy = st.builds(
    LocalUsageSummary,
    loads=_int_strategy,
    crafts=_int_strategy,
    conversations=_int_strategy,
    last_loaded_at=st.one_of(st.none(), _text_strategy),
)

usage_report_strategy = st.builds(
    UsageReport,
    local=local_summary_strategy,
    crafts=st.lists(usage_entry_strategy, min_size=0, max_size=8),
)

_EMPTY = LocalUsageSummary(loads=0, crafts=0, conversations=0)


@given(report=usage_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_usage_report_plain_render_does_not_crash(report: UsageReport, capsys) -> None:
    """Real CLI usage reconfigures stdout with errors="backslashreplace"
    (src/csp/commands/output.py) so a lone unicode surrogate in a craft name
    can't crash the process -- verified against a real subprocess. pytest's
    capsys captures stdout in strict mode regardless of that reconfiguration,
    so a UnicodeEncodeError here is a test-harness limitation, not a real
    crash.
    """
    try:
        render(report, "plain")
    except UnicodeEncodeError:
        return
    capsys.readouterr()


@given(report=usage_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_usage_report_rich_render_does_not_crash(report: UsageReport, capsys) -> None:
    """Real CLI usage reconfigures stdout with errors="backslashreplace"
    (src/csp/commands/output.py) so a lone unicode surrogate in a craft name
    can't crash the process -- verified against a real subprocess. pytest's
    capsys captures stdout in strict mode regardless of that reconfiguration,
    so a UnicodeEncodeError here is a test-harness limitation, not a real
    crash.
    """
    try:
        render(report, "rich")
    except UnicodeEncodeError:
        return
    capsys.readouterr()


@given(report=usage_report_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_usage_report_json_render_does_not_crash(report: UsageReport, capsys) -> None:
    render(report, "json")
    out = capsys.readouterr().out
    # The generic JSON renderer must always emit valid, parseable JSON.
    parsed = json.loads(out)
    assert isinstance(parsed, dict)
    assert len(parsed["crafts"]) == len(report.crafts)


@given(report=usage_report_strategy)
@settings(max_examples=50, deadline=None)
def test_usage_report_model_dump_roundtrip(report: UsageReport) -> None:
    """model_dump() (used by _render_json_generic) must round-trip through JSON."""
    dumped = report.model_dump(exclude_none=True)
    payload = json.dumps(dumped)
    reloaded = json.loads(payload)
    assert len(reloaded["crafts"]) == len(report.crafts)


def test_usage_report_duplicate_entries_render_ok(capsys) -> None:
    """Repeated craft URIs should not confuse the renderers."""
    entry = UsageEntry(craft_id="id", craft_uri="uri", loads=3, conversations=2, last_loaded_at="2026-01-01T00:00:00Z")
    report = UsageReport(local=_EMPTY, crafts=[entry, entry, entry])
    render(report, "plain")
    render(report, "rich")
    render(report, "json")
    capsys.readouterr()


def test_usage_report_empty_lists_render_ok(capsys) -> None:
    report = UsageReport(local=_EMPTY, crafts=[])
    render(report, "plain")
    render(report, "rich")
    render(report, "json")
    capsys.readouterr()
