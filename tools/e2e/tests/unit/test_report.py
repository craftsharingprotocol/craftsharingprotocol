"""Session results round-trip through disk, and the report groups repeats and flags flaky scenarios."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from csp_e2e.checks import CheckCollector
from csp_e2e.records import Outcome, SessionResult, ToolInfo, Turn
from csp_e2e.report import main, normalize_reason, render, summarize
from csp_e2e.results import attempts, canonical_name, load_results, load_run, record, write_result

RUN = "run-1"


def result(
    name: str, outcome: Outcome | None, *, reason: str | None = None, seconds: float = 10.0, turns: int = 2, n: int = 0
) -> SessionResult:
    return SessionResult(
        session_id=f"{n:06d}-id",
        test_name=name,
        initial_prompt="prompt",
        started_at=f"2026-10-30T12:00:{n:02d}+00:00",
        run_id=RUN,
        ended_at=f"2026-10-30T12:01:{n:02d}+00:00",
        duration_seconds=seconds,
        outcome=outcome,
        failure_reason=reason,
        turns=[Turn.for_user(i + 1, "x") for i in range(turns)],
    )


def store(tmp_path: Path, *results: SessionResult) -> None:
    for item in results:
        write_result(tmp_path, RUN, item)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("test_capture[2-5]", "test_capture"),
        ("test_capture[small-2-5]", "test_capture[small]"),
        ("test_capture", "test_capture"),
        ("test_capture[small]", "test_capture[small]"),
    ],
)
def test_canonical_name_strips_the_repeat_counter(raw: str, expected: str) -> None:
    assert canonical_name(raw) == expected


def test_results_round_trip_through_disk(tmp_path: Path) -> None:
    store(tmp_path, result("test_a[1-2]", "pass", seconds=12.5, turns=3))

    (record,) = load_results(tmp_path, RUN)

    assert (record.test_name, record.outcome, record.duration_seconds, record.turn_count) == ("test_a", "pass", 12.5, 3)
    assert record.path.is_file()


def test_sessions_with_the_same_id_prefix_keep_separate_results(tmp_path: Path) -> None:
    """A passing session must not overwrite a failure that started in the same second with the same UUID prefix."""
    failed = result("test_a", "fail", reason="no craft saved")
    passed = result("test_a", "pass")
    failed.session_id = "abcdef00-0000-4000-8000-000000000000"
    passed.session_id = "abcdef11-0000-4000-8000-000000000000"

    failed_path = write_result(tmp_path, RUN, failed)
    passed_path = write_result(tmp_path, RUN, passed)

    assert failed_path != passed_path
    assert record(tmp_path, RUN, failed, CheckCollector()) == failed_path
    assert sorted(item.outcome for item in load_results(tmp_path, RUN)) == ["fail", "pass"]
    assert "**Outcome:** fail" in failed_path.with_suffix(".md").read_text(encoding="utf-8")
    assert "**Outcome:** pass" in passed_path.with_suffix(".md").read_text(encoding="utf-8")
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 1


def test_a_session_with_no_recorded_outcome_is_not_a_pass(tmp_path: Path) -> None:
    """A scenario that forgot to record a verdict must not look green."""
    store(tmp_path, result("test_a", None))

    (report,) = summarize(load_results(tmp_path, RUN))

    assert report.passed == 0
    assert report.failures[0].reason.startswith("[unknown]")


def test_unreadable_files_are_listed_and_fail_the_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A damaged result file, such as one cut off by a killed job, must not let the report say everything passed."""
    store(tmp_path, result("test_a", "pass"))
    (tmp_path / RUN / "session_broken.json").write_text('{"session": {"outcome": "fa')
    (tmp_path / RUN / "session_empty.json").write_text("{}")

    loaded = load_run(tmp_path, RUN)

    assert [r.test_name for r in loaded.records] == ["test_a"]
    assert [path.name for path in loaded.unreadable] == ["session_broken.json", "session_empty.json"]
    assert [r.test_name for r in load_results(tmp_path, RUN)] == ["test_a"]
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 1
    text = capsys.readouterr().out
    assert "All sessions passed." not in text
    assert "Unreadable results:" in text and "session_broken.json" in text


def test_repeats_group_by_scenario_with_pass_rate_timing_and_turns(tmp_path: Path) -> None:
    store(
        tmp_path,
        result("test_a[1-3]", "pass", seconds=10, turns=2, n=1),
        result("test_a[2-3]", "pass", seconds=30, turns=4, n=2),
        result("test_a[3-3]", "fail", reason="no craft saved", seconds=20, turns=6, n=3),
        result("test_b", "pass", n=4),
    )

    a, b = summarize(load_results(tmp_path, RUN))

    assert (a.test_name, a.total, a.passed, a.pass_percent) == ("test_a", 3, 2, 66)
    assert (a.min_seconds, a.median_seconds, a.max_seconds, a.mean_turns) == (10, 20, 30, 4)
    assert (b.test_name, b.total, b.passed, b.failures) == ("test_b", 1, 1, ())


def test_the_same_failure_groups_across_runs_despite_ids() -> None:
    first = normalize_reason("error", "craft 123e4567-e89b-12d3-a456-426614174000 missing")
    second = normalize_reason("error", "craft 987e6543-e21b-12d3-a456-426614174999 missing")

    assert first == second == "[error] craft <id> missing"
    assert normalize_reason("fail", None) == "[fail] (no reason)"
    assert (
        normalize_reason("fail", "AssertionError: assert 1 == 2\n +  where 1 = count()")
        == "[fail] AssertionError: assert 1 == 2 + where 1 = count()"
    )


def test_the_report_flags_flaky_unreliable_and_failing_scenarios(tmp_path: Path) -> None:
    """Only attempts that disagree are flaky. A scenario that never passed is failing, however often it ran."""
    store(
        tmp_path,
        *[result("steady", "pass", n=i) for i in range(3)],
        result("mostly", "pass", n=4),
        result("mostly", "pass", n=5),
        result("mostly", "fail", reason="timeout waiting", n=6),
        result("flaky", "fail", reason="boom", n=7),
        result("flaky", "pass", n=8),
        result("flaky", "fail", reason="boom", n=9),
        result("broken", "fail", reason="no draft", n=10),
        result("broken", "error", reason="agent exited 1", n=11),
        result("once", "timeout", reason="timeout", n=12),
    )

    text = render(summarize(load_results(tmp_path, RUN)), RUN)
    rows = {line.split()[0]: line for line in text.splitlines() if "pass (" in line}

    assert rows["steady"].endswith("turns]")
    assert rows["mostly"].endswith("(!)")
    assert rows["flaky"].endswith("** FLAKY **")
    assert rows["broken"].endswith("** FAILING **")
    assert rows["once"].endswith("** FAILING **")
    assert "[fail] boom  (x2)" in text
    assert "12 sessions for run run-1" in text


def test_seed_unavailable_sessions_are_listed_apart_and_never_count_as_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store(
        tmp_path,
        result("partly", "pass", seconds=10, turns=4, n=1),
        result("partly", "pass", seconds=30, turns=6, n=2),
        result("partly", "seed_unavailable", reason="no seed", seconds=0, turns=0, n=3),
        result("old", "seed_unavailable", reason="the seed needs csp craft audit", seconds=0, turns=0, n=4),
    )

    old, partly = summarize(load_results(tmp_path, RUN))

    assert (partly.total, partly.passed, partly.failures, partly.not_run_count) == (2, 2, (), 1)
    assert (partly.median_seconds, partly.mean_turns, partly.mark) == (20, 5, "")
    assert (old.total, old.failures, old.not_run_count, old.mark) == (0, (), 1, "")
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    rows = {line.split()[0]: line for line in text.split("\n\n")[1].splitlines()}
    assert rows["partly"].endswith("2/2 pass (100%)  [20s median, 10s-30s range, 5.0 turns]  (1 seed unavailable)")
    assert rows["old"].endswith("did not run  (1 seed unavailable)")
    assert "Every session that ran passed." in text
    assert "Not run: these sessions did not reach a verdict, so they count neither as passes nor failures." in text
    assert "  old  [seed_unavailable] the seed needs csp craft audit  (x1)" in text
    assert "4 sessions for run run-1" in text


def test_skipped_sessions_are_listed_apart_and_never_count_as_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test that skipped itself reached no verdict: it is neither a pass nor a failure, as D7 requires."""
    store(
        tmp_path,
        result("partly", "pass", n=1),
        result("partly", "skipped", reason="Skipped: quota exhausted", n=2),
        result("partly", "seed_unavailable", reason="no seed", n=3),
        result("skipped_only", "skipped", reason="Skipped: the model did not comply", n=4),
    )

    partly, skipped_only = summarize(load_results(tmp_path, RUN))

    assert (partly.total, partly.passed, partly.not_run_count) == (1, 1, 2)
    assert (skipped_only.total, skipped_only.passed, skipped_only.mark) == (0, 0, "")
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    rows = {line.split()[0]: line for line in text.split("\n\n")[1].splitlines()}
    assert rows["partly"].endswith("(1 seed unavailable, 1 skipped)")
    assert rows["skipped_only"].endswith("did not run  (1 skipped)")
    assert "  skipped_only  [skipped] Skipped: the model did not comply  (x1)" in text

    write_result(tmp_path, "all-skipped", result("skipped_only", "skipped", reason="Skipped: no quota"))
    assert main(["--run-id", "all-skipped", "--dir", str(tmp_path)]) == 2


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store(tmp_path, result("ok", "pass"))
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 0
    assert "All sessions passed." in capsys.readouterr().out

    store(tmp_path, result("bad", "timeout", reason="timeout", n=1))
    assert main(["--run-id", RUN, "--dir", str(tmp_path)]) == 1

    assert main(["--run-id", "other", "--dir", str(tmp_path)]) == 2
    assert main(["--run-id", RUN, "--dir", str(tmp_path / "missing")]) == 2

    write_result(tmp_path, "unseeded", result("old", "seed_unavailable", reason="no seed"))
    assert main(["--run-id", "unseeded", "--dir", str(tmp_path)]) == 2
    assert "No session ran." in capsys.readouterr().out


def test_attempt_ids_group_back_into_one_scenario() -> None:
    assert attempts(3) == ["1-3", "2-3", "3-3"]
    assert {canonical_name(f"test_x[{attempt}]") for attempt in attempts(3)} == {"test_x"}
    with pytest.raises(ValueError, match="at least 1"):
        attempts(0)


def test_a_result_is_written_with_a_readable_transcript(tmp_path: Path) -> None:
    """The Markdown carries the outcome, the commands run, and each turn, next to the JSON a report reads."""
    item = result("scenario[1-1]", "fail", reason="no new craft")
    item.turns = [
        Turn.for_user(1, "save it"),
        Turn(2, "2026-01-01T10:00:00+00:00", "assistant", "tool_use", tool=ToolInfo("Bash", "csp craft list")),
        Turn(3, "2026-01-01T10:00:01+00:00", "tool", "tool_result", tool=ToolInfo("tool", None, 1, "boom")),
    ]

    path = write_result(tmp_path, RUN, item)

    text = path.with_suffix(".md").read_text()
    assert "**Outcome:** fail" in text
    assert "no new craft" in text
    assert "- `csp craft list`" in text
    assert "> error: boom" in text


def test_record_keeps_an_outcome_the_session_already_set(tmp_path: Path) -> None:
    """The checks fill in pass or fail, but never hide how the driver recorded an early ending."""

    def saved_a_craft(held: bool) -> CheckCollector:
        checks = CheckCollector()
        checks.expect("saved a craft", held)
        return checks

    record(tmp_path, RUN, result("passed", None), saved_a_craft(True))
    record(tmp_path, RUN, result("failed", None, n=1), saved_a_craft(False))
    record(tmp_path, RUN, result("slow", "timeout", reason="timeout", n=2), saved_a_craft(True))
    record(tmp_path, RUN, result("broken", "error", reason="agent exited 7", n=3), saved_a_craft(True))
    record(tmp_path, RUN, result("prior-failure", "fail", reason="missing draft", n=4), saved_a_craft(True))
    record(tmp_path, RUN, result("asked", "unscripted_question", reason="Which store?", n=5), saved_a_craft(False))
    record(tmp_path, RUN, result("unseeded", "seed_unavailable", reason="no seed", n=6), saved_a_craft(False))
    record(tmp_path, RUN, result("chatty", "max_turns_exceeded", reason="turn budget", n=7), saved_a_craft(False))

    by_name = {r.test_name: (r.outcome, r.failure_reason) for r in load_results(tmp_path, RUN)}
    assert by_name == {
        "passed": ("pass", None),
        "failed": ("fail", "failed checks: saved a craft"),
        "slow": ("timeout", "timeout"),
        "broken": ("error", "agent exited 7"),
        "prior-failure": ("fail", "missing draft"),
        "asked": ("unscripted_question", "Which store?"),
        "unseeded": ("seed_unavailable", "no seed"),
        "chatty": ("max_turns_exceeded", "turn budget"),
    }


def test_native_evidence_survives_workspace_cleanup(tmp_path: Path) -> None:
    native = tmp_path / "workspace" / "stdout.jsonl"
    native.parent.mkdir()
    native.write_text('{"type":"turn.completed"}\n')
    session = result("native", "pass")
    session.host = "fake"
    session.artifacts = [str(native)]

    saved = write_result(tmp_path / "results", RUN, session)
    native.unlink()

    data = json.loads(saved.read_text())
    archived = data["session"]["artifacts"][0]
    assert Path(archived).read_text() == '{"type":"turn.completed"}\n'
    assert "native" in saved.with_suffix(".md").read_text()


def test_artifacts_with_the_same_name_are_both_archived(tmp_path: Path) -> None:
    for folder, content in (("a", "A"), ("b", "B")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "events.jsonl").write_text(content)
    session = result("logs", "pass")
    session.artifacts = [str(tmp_path / "a" / "events.jsonl"), str(tmp_path / "b" / "events.jsonl")]

    saved = write_result(tmp_path / "results", RUN, session)
    write_result(tmp_path / "results", RUN, session)  # record() writes the same result again

    archived = [Path(path) for path in json.loads(saved.read_text())["session"]["artifacts"]]
    assert [(path.name, path.read_text()) for path in archived] == [("0-events.jsonl", "A"), ("1-events.jsonl", "B")]
    assert sorted(path.name for path in archived[0].parent.iterdir()) == ["0-events.jsonl", "1-events.jsonl"]


def test_a_missing_artifact_never_stops_the_result_from_being_written(tmp_path: Path) -> None:
    """A host that crashed before writing a log it listed still leaves a result the report counts."""
    (tmp_path / "logs").mkdir()
    stdout = tmp_path / "logs" / "stdout.jsonl"
    stdout.write_text("{}\n")
    never, folder = str(tmp_path / "never.log"), str(tmp_path / "logs")
    session = result("crashed", "error", reason="agent exited 1")
    session.artifacts = [never, folder, str(stdout)]

    saved = write_result(tmp_path / "results", RUN, session)

    data = json.loads(saved.read_text())["session"]
    assert [Path(path).name for path in data["artifacts"]] == ["2-stdout.jsonl"]
    assert data["missing_artifacts"] == [never, folder]
    assert f"missing, not archived: `{never}`" in saved.with_suffix(".md").read_text()
    assert [r.outcome for r in load_results(tmp_path / "results", RUN)] == ["error"]


def test_results_are_written_in_utf_8_whatever_the_locale(tmp_path: Path) -> None:
    """With warn_default_encoding, any read or write that falls back to the locale's encoding raises."""
    script = f"""
from pathlib import Path
from csp_e2e.records import SessionResult, Turn
from csp_e2e.results import load_run, write_result

result = SessionResult("s1", "unicode", "prompt", "2026-12-22T10:00:00+00:00", "run-1")
result.turns = [Turn.for_user(1, "Ship it \\u2192 now \\u2b21 \\U0001f680")]
write_result(Path({str(tmp_path)!r}), "run-1", result)
assert not load_run(Path({str(tmp_path)!r}), "run-1").unreadable
"""
    subprocess.run(
        [sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c", script], check=True
    )

    (path,) = (tmp_path / "run-1").glob("session_*.json")
    assert "\u2b21 \U0001f680" in path.with_suffix(".md").read_text(encoding="utf-8")
    assert not [entry.name for entry in (tmp_path / "run-1").iterdir() if entry.name.startswith(".")]
