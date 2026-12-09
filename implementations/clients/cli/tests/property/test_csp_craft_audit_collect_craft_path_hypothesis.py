"""Property checks for Python audit collection and JSON output.

The audit collection command delegates to
``csp.workflow.security_auditor.collect(files)`` and returns::

    {"content": str, "warnings": list[{"file": str, "severity": str,
                                        "category": str, "description": str}]}

Two things are fuzzed here, since the bug class of interest is a shape
mismatch in the read-then-render pipeline, not argv-parsing errors:

1. Arbitrary-but-valid instances of the *return shape* fed straight into
   ``emit_json``, bypassing the CLI/workspace/filesystem layers entirely.
2. Arbitrary ``iter_craft_files`` yields fed into the real ``collect()``
   producer function (as a plain list of entries), whose output is then
   fed into ``emit_json`` -- exercising the actual read-side logic (binary
   detection, path-traversal/unreadable markers, truncation at
   ``MAX_CONTENT_CHARS``) with fuzzed bytes/unicode/errors.
"""

from __future__ import annotations

import json

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from csp.commands.output import emit_json
from csp.workflow.security_auditor import MAX_CONTENT_CHARS, AuditCollectResult, collect

# ---------------------------------------------------------------------------
# Strategies matching the audit_collect() return shape
# ---------------------------------------------------------------------------

_text_strategy = st.one_of(
    st.just(""),
    st.text(min_size=0, max_size=5),
    st.text(alphabet=st.characters(min_codepoint=0x1, max_codepoint=0x10FFFF), min_size=0, max_size=20),
    st.text(min_size=200, max_size=2000),  # very long strings
)

_severity_strategy = st.one_of(
    st.sampled_from(["critical", "warning", "info", ""]),
    _text_strategy,
)

_category_strategy = st.one_of(
    st.sampled_from(["path-traversal", "unreadable-file", "obfuscated-payload", "binary-file", "oversized-content"]),
    _text_strategy,
)

# finding dict, as produced by csp.workflow.security_auditor._finding()
_finding_strategy = st.builds(
    dict,
    file=_text_strategy,
    severity=_severity_strategy,
    category=_category_strategy,
    description=_text_strategy,
)

_collect_result_strategy = st.builds(
    dict,
    content=_text_strategy,
    warnings=st.lists(_finding_strategy, min_size=0, max_size=10),
)


class _FakeCtx:
    """Stand-in for the typer Context; emit_json's get_mode() falls back to
    the module-level default MODE when ctx isn't a click.Context."""


@given(result=_collect_result_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_audit_collect_shape_emit_json_does_not_crash(result: dict, capsys) -> None:
    emit_json(_FakeCtx(), result)
    capsys.readouterr()


@given(result=_collect_result_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_audit_collect_shape_emit_json_produces_valid_json(result: dict, capsys) -> None:
    emit_json(_FakeCtx(), result)
    raw = capsys.readouterr().out
    parsed = json.loads(raw)
    assert parsed["content"] == result["content"]
    assert len(parsed["warnings"]) == len(result["warnings"])
    for original, restored in zip(result["warnings"], parsed["warnings"], strict=True):
        assert restored["file"] == original["file"]
        assert restored["severity"] == original["severity"]
        assert restored["category"] == original["category"]
        assert restored["description"] == original["description"]


# ---------------------------------------------------------------------------
# Fuzzing the real producer: csp.workflow.security_auditor.collect() against arbitrary
# (rel, raw, error) tuples, feeding
# its actual output into emit_json.
# ---------------------------------------------------------------------------


_rel_strategy = st.one_of(
    st.just(""),
    st.text(min_size=0, max_size=10),
    st.text(alphabet=st.characters(min_codepoint=0x1, max_codepoint=0x10FFFF), min_size=0, max_size=15),
    st.sampled_from(["a.md", "a.py", "../escape.md", "sub/dir/file.txt", "no-extension", "🎉.md"]),
)

# error is None with arbitrary bytes content, or one of the two sentinel
# error strings (rel/raw only; raw is None in those cases per the real
# ``iter_craft_files`` contract).
_file_entry_strategy = st.one_of(
    st.tuples(_rel_strategy, st.binary(min_size=0, max_size=1000), st.none()),
    st.tuples(_rel_strategy, st.none(), st.just("path-traversal")),
    st.tuples(_rel_strategy, st.none(), st.just("unreadable")),
    # Content that is likely to look "binary" (high proportion of control bytes).
    st.tuples(
        _rel_strategy,
        st.binary(min_size=0, max_size=200).map(lambda b: bytes([0] * 50) + b),
        st.none(),
    ),
    # A single very large file, to exercise MAX_CONTENT_CHARS truncation.
    st.tuples(_rel_strategy, st.just(b"x" * (MAX_CONTENT_CHARS + 500)), st.none()),
)

_files_list_strategy = st.lists(_file_entry_strategy, min_size=0, max_size=8)


@given(files=_files_list_strategy)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_audit_collect_producer_output_renders_ok(files, capsys) -> None:
    result = collect(files)

    assert isinstance(result, AuditCollectResult)
    assert isinstance(result.content, str)
    assert isinstance(result.warnings, list)
    for w in result.warnings:
        # AuditFinding sets extra="allow", so assert the declared fields are all
        # present rather than that nothing else is.
        assert {"file", "severity", "category", "description"} <= set(w.model_dump())

    emit_json(_FakeCtx(), result)
    raw = capsys.readouterr().out
    parsed = json.loads(raw)
    assert parsed["content"] == result.content
    assert len(parsed["warnings"]) == len(result.warnings)


@given(
    files=st.lists(
        st.tuples(st.just("dup.md"), st.just(b"same content"), st.none()),
        min_size=2,
        max_size=5,
    )
)
@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_audit_collect_duplicate_entries_render_ok(files, capsys) -> None:
    """Repeated identical filenames should not crash the collector or renderer."""
    result = collect(files)
    emit_json(_FakeCtx(), result)
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["content"].count("--- file: dup.md ---") == len(files)


# ---------------------------------------------------------------------------
# Fixed edge-case regression tests
# ---------------------------------------------------------------------------


def test_audit_collect_empty_craft_renders_ok(capsys) -> None:
    result = collect([])
    emit_json(_FakeCtx(), result)
    parsed = json.loads(capsys.readouterr().out)
    assert parsed == {"content": "", "warnings": []}


def test_audit_collect_unicode_filename_and_content_render_ok(capsys) -> None:
    result = collect([("🎉/café.md", "héllo wörld — 日本語".encode(), None)])
    emit_json(_FakeCtx(), result)
    parsed = json.loads(capsys.readouterr().out)
    assert "café.md" in parsed["content"]
    assert "日本語" in parsed["content"]


def test_audit_collect_oversized_content_truncates_and_renders_ok(capsys) -> None:
    result = collect([("big.md", b"x" * (MAX_CONTENT_CHARS + 1000), None)])
    assert any(w.category == "oversized-content" for w in result.warnings)
    emit_json(_FakeCtx(), result)
    parsed = json.loads(capsys.readouterr().out)
    assert len(parsed["content"]) <= MAX_CONTENT_CHARS + 200  # header text adds a little overhead


def test_audit_collect_path_traversal_and_unreadable_render_ok(capsys) -> None:
    result = collect(
        [
            ("../escape.md", None, "path-traversal"),
            ("locked.md", None, "unreadable"),
        ]
    )
    categories = {w.category for w in result.warnings}
    assert categories == {"path-traversal", "unreadable-file"}
    emit_json(_FakeCtx(), result)
    parsed = json.loads(capsys.readouterr().out)
    assert len(parsed["warnings"]) == 2
