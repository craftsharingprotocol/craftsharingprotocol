"""Named checks: each is recorded with its own status, and none hides how a session ended."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp_e2e.checks import CheckCollector
from csp_e2e.records import Check, Outcome, SessionResult
from csp_e2e.results import load_results, record


def result(outcome: Outcome | None = None, reason: str | None = None) -> SessionResult:
    return SessionResult(
        "s1", "scenario", "prompt", "2026-12-23T10:00:00+00:00", "run-1", outcome=outcome, failure_reason=reason
    )


@pytest.mark.parametrize(
    "outcome", ["timeout", "error", "max_turns_exceeded", "unscripted_question", "seed_unavailable"]
)
@pytest.mark.parametrize("held", [True, False], ids=["checks-pass", "checks-fail"])
def test_checks_never_replace_an_early_ending(outcome: Outcome, held: bool) -> None:
    checks = CheckCollector()
    checks.expect("ran csp", held)
    session = result(outcome, "how it ended")

    checks.finalize(session)

    assert (session.outcome, session.failure_reason) == (outcome, "how it ended")
    assert session.checks == [Check("ran csp", "state", "pass" if held else "fail")]


def test_a_warn_is_reported_but_does_not_fail_the_session() -> None:
    checks = CheckCollector()
    checks.expect("ran csp", True, category="behavior")
    checks.expect("answered in one turn", False, on_fail="warn", category="behavior")
    session = result()

    checks.finalize(session)

    assert (session.outcome, session.failure_reason) == ("pass", None)
    assert [c.status for c in session.checks] == ["pass", "warn"]


def test_an_exception_inside_expect_is_a_failed_check_and_later_checks_still_run() -> None:
    checks = CheckCollector()

    held = checks.expect("first craft is retry-calls", lambda: [][0] == "retry-calls")
    checks.expect("ran csp", True)

    assert held is False
    first, second = checks_of(checks)
    assert first == Check("first craft is retry-calls", "state", "fail", "IndexError: list index out of range")
    assert second.status == "pass"


def test_expect_block_records_an_assertion_message() -> None:
    checks = CheckCollector()
    found = ["retry-calls"]

    with checks.expect_block("saved two crafts"):
        assert len(found) == 2, f"saved {len(found)} craft"
    with checks.expect_block("no assertion message"):
        raise AssertionError()
    with checks.expect_block("store reachable", on_fail="warn"):
        raise OSError("store offline")
    with checks.expect_block("named the craft"):
        assert "retry-calls" in found

    saved, bare, offline, named = checks_of(checks)
    # pytest's assertion rewriting appends the failed expression to the message, after the message itself.
    assert saved.status == "fail" and (saved.details or "").splitlines()[0] == "saved 1 craft"
    assert bare == Check("no assertion message", "state", "fail", "assertion failed")
    assert offline == Check("store reachable", "state", "warn", "OSError: store offline")
    assert named == Check("named the craft", "state", "pass")


def test_a_skip_inside_expect_block_ends_the_test_and_records_no_check() -> None:
    checks = CheckCollector()

    with pytest.raises(pytest.skip.Exception):
        with checks.expect_block("store reachable"):
            pytest.skip("quota exhausted")

    assert checks_of(checks) == []


def test_every_failed_check_is_named_in_the_failure_reason() -> None:
    """The first failure doesn't hide the rest: the report groups on this reason."""
    checks = CheckCollector()
    checks.expect("ran csp", False)
    checks.expect("named the craft", True)
    checks.expect("saved a draft", False)
    session = result()

    checks.finalize(session)

    assert (session.outcome, session.failure_reason) == ("fail", "failed checks: ran csp, saved a draft")


def test_extended_checks_keep_their_order_and_count_like_any_other() -> None:
    checks = CheckCollector()
    checks.expect("ran csp", True)
    checks.extend([Check("answer is accurate", "rubric", "fail", "names a craft that doesn't exist")])
    session = result()

    checks.finalize(session)
    checks.expect("added after finalize", True)

    assert [c.name for c in session.checks] == ["ran csp", "answer is accurate"]
    assert session.outcome == "fail"


def test_recorded_checks_reach_the_json_result_and_the_transcript(tmp_path: Path) -> None:
    """The transcript lists every check with its status, the passing ones too, and each check's details."""
    checks = CheckCollector()
    checks.expect("ran csp", True, category="behavior")
    checks.expect("answered in one turn", False, on_fail="warn", category="behavior")
    with checks.expect_block("saved a draft"):
        raise AssertionError("no draft in the store\nstore: file:///tmp/store")
    session = result()

    path = record(tmp_path, "run-1", session, checks)

    assert json.loads(path.read_text())["session"]["checks"] == [
        {"name": "ran csp", "category": "behavior", "status": "pass", "details": None},
        {"name": "answered in one turn", "category": "behavior", "status": "warn", "details": None},
        {
            "name": "saved a draft",
            "category": "state",
            "status": "fail",
            "details": "no draft in the store\nstore: file:///tmp/store",
        },
    ]
    assert [(r.outcome, r.failure_reason) for r in load_results(tmp_path, "run-1")] == [
        ("fail", "failed checks: saved a draft")
    ]
    text = path.with_suffix(".md").read_text()
    assert (
        "## Checks (1 pass, 1 fail, 1 warn)\n"
        "- pass: ran csp (behavior)\n"
        "- warn: answered in one turn (behavior)\n"
        "- fail: saved a draft (state)\n"
        "  > no draft in the store\n"
        "  > store: file:///tmp/store\n"
    ) in text


def checks_of(collector: CheckCollector) -> list[Check]:
    session = result()
    collector.finalize(session)
    return session.checks
