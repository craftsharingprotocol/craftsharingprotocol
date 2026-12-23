"""The session loop against a scripted in-memory host: transcripts, multi-turn, deadlines, and early endings."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from csp_e2e import session as session_module
from csp_e2e.checks import CheckCollector
from csp_e2e.contracts import AgentRun, Conversation, Emit, Host
from csp_e2e.detectors import ran_csp
from csp_e2e.records import SessionResult, ToolInfo, Turn, now
from csp_e2e.results import load_results, record, write_result
from csp_e2e.session import AgentSession, SeedUnavailableError, UnscriptedQuestionError, run_parallel


class Hang:
    """A step item that waits out the deadline and times out, as a host reading from a silent agent does."""


HANG = Hang()


@dataclass(frozen=True)
class Raw:
    """A step item emitted exactly as given, timestamp included, where other turns are stamped as they're emitted."""

    turn: Turn


# The items one turn plays, in order.
Step = Sequence[Turn | Raw | Exception | Hang]


def say(content: str) -> Turn:
    return Turn(0, now(), "assistant", "text", content=content)


def call(command: str) -> Turn:
    return Turn(0, now(), "assistant", "tool_use", tool=ToolInfo("Bash", command))


def output(text: str) -> Turn:
    return Turn(0, now(), "tool", "tool_result", tool=ToolInfo("tool", exit_code=0, output=text))


class ScriptedConversation(Conversation):
    """Plays one step per turn. A step emits its turns in order, raises an exception it holds, or waits at HANG.

    Each message received is also appended to a native log, which becomes the conversation's one artifact.
    """

    def __init__(self, steps: tuple[Step, ...], native: Path, close_error: Exception | None) -> None:
        self.steps = list(steps)
        self.native = native
        self.close_error = close_error
        self.messages: list[str] = []
        self.closed = False

    @property
    def artifacts(self) -> list[str]:
        return [str(self.native)]

    def turn(self, message: str, *, deadline: float, emit: Emit) -> None:
        self.messages.append(message)
        with self.native.open("a") as log:
            log.write(json.dumps({"message": message}) + "\n")
        for item in self.steps.pop(0) if self.steps else []:
            if isinstance(item, Hang):
                time.sleep(max(0.0, deadline - time.monotonic()))
                raise TimeoutError("session deadline exceeded")
            if isinstance(item, Exception):
                raise item
            emit(item.turn if isinstance(item, Raw) else replace(item, timestamp=now()))

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class ScriptedHost(Host):
    @property
    def name(self) -> str:
        return "scripted"

    def __init__(self, *steps: Step, open_error: Exception | None = None, close_error: Exception | None = None) -> None:
        self.steps = steps
        self.open_error = open_error
        self.close_error = close_error
        self.conversation: ScriptedConversation | None = None

    def resolve_plugin(self, requested: str | None) -> str:
        return requested or "dev"

    def prepare(self, run: AgentRun, base: Path) -> AgentRun:
        return run

    def open(self, run: AgentRun, *, multi_turn: bool) -> Conversation:
        if self.open_error is not None:
            raise self.open_error
        self.conversation = ScriptedConversation(self.steps, run.project / "native.jsonl", self.close_error)
        return self.conversation


def session_for(tmp_path: Path, host: ScriptedHost, *, max_turns: int = 20, save=None) -> AgentSession:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    run = AgentRun(project=project, workspace=tmp_path / "workspace", env={}, host=host)
    return AgentSession("scripted", run, run_id="run-1", max_turns=max_turns, save=save)


def test_single_shot_records_the_transcript(tmp_path: Path) -> None:
    """Turns are kept in order and numbered, and the final response follows the last tool call."""
    host = ScriptedHost([say("Looking."), call("csp status"), output("ok"), say("All good.")])

    result = session_for(tmp_path, host).run_single_shot("check status")

    assert [(t.id, t.role, t.type) for t in result.turns] == [
        (1, "user", "text"),
        (2, "assistant", "text"),
        (3, "assistant", "tool_use"),
        (4, "tool", "tool_result"),
        (5, "assistant", "text"),
    ]
    assert result.tool_inputs() == ["csp status"]
    assert result.final_response() == "All good."
    assert (result.outcome, result.failure_reason) == (None, None)
    assert result.host == "scripted"
    assert result.artifacts == [str(tmp_path / "project" / "native.jsonl")]
    assert host.conversation is not None and host.conversation.closed


@pytest.mark.parametrize("failure", [AssertionError("missing draft"), LookupError("no store matched")])
def test_recorded_sessions_retain_scenario_exceptions(tmp_path: Path, failure: Exception) -> None:
    results = tmp_path / "results"
    host = ScriptedHost([say("Done.")])

    with pytest.raises(type(failure), match=str(failure)):
        with session_for(tmp_path, host, save=partial(write_result, results, "run-1")) as session:
            outcome = session.run_single_shot("save it")
            assert load_results(results, "run-1")[0].outcome == "unknown"
            record(results, "run-1", outcome, CheckCollector())
            raise failure

    saved = load_results(results, "run-1")[0]
    assert saved.outcome == ("fail" if isinstance(failure, AssertionError) else "error")
    assert saved.failure_reason == f"{type(failure).__name__}: {failure}"
    data = json.loads(saved.path.read_text())
    assert data["session"]["traceback"].startswith("Traceback (most recent call last):")
    assert data["turns"][-1]["content"] == "Done."
    (archived,) = data["session"]["artifacts"]
    assert json.loads(Path(archived).read_text()) == {"message": "save it"}


def test_the_failed_checks_survive_the_assertion_that_follows(tmp_path: Path) -> None:
    """record() then assert is the documented pattern, so the checks that failed are what the report shows."""
    results = tmp_path / "results"

    with pytest.raises(AssertionError):
        with session_for(tmp_path, ScriptedHost([say("Done.")]), save=partial(write_result, results, "run-1")) as s:
            outcome = s.run_single_shot("save it")
            checks = CheckCollector()
            checks.expect("saved a craft", ran_csp(outcome))
            record(results, "run-1", outcome, checks)
            assert outcome.outcome == "pass", outcome.failure_reason

    (saved,) = load_results(results, "run-1")
    assert (saved.outcome, saved.failure_reason) == ("fail", "failed checks: saved a craft")
    assert "AssertionError" in json.loads(saved.path.read_text())["session"]["traceback"]


@pytest.mark.parametrize(
    ("stop", "raised", "expected"),
    [
        (lambda: pytest.fail("no draft was created"), pytest.fail.Exception, "fail"),
        (lambda: pytest.skip("quota exhausted"), pytest.skip.Exception, "skipped"),
        (lambda: pytest.xfail("known bug"), pytest.xfail.Exception, "skipped"),
    ],
    ids=["fail", "skip", "xfail"],
)
def test_pytest_outcomes_in_a_session_are_recorded_as_what_they_mean(
    tmp_path: Path, stop, raised: type[BaseException], expected: str
) -> None:
    """pytest.fail() is a failed check, not an error, and a skip is neither a pass nor a failure."""
    results = tmp_path / "results"

    with pytest.raises(raised):
        with session_for(tmp_path, ScriptedHost([say("Done.")]), save=partial(write_result, results, "run-1")) as s:
            record(results, "run-1", s.run_single_shot("go"), CheckCollector())
            stop()

    (saved,) = load_results(results, "run-1")
    assert saved.outcome == expected


def test_an_exception_in_a_reply_preserves_the_partial_conversation(tmp_path: Path) -> None:
    results = tmp_path / "results"
    host = ScriptedHost([say("Which draft?")])

    def reply(_: str) -> str:
        raise LookupError("missing reply")

    with pytest.raises(LookupError, match="missing reply"):
        with session_for(tmp_path, host, save=partial(write_result, results, "run-1")) as session:
            session.run_multi_turn("save it", reply)

    saved = load_results(results, "run-1")[0]
    assert saved.outcome == "error"
    assert "missing reply" in (saved.failure_reason or "")
    assert json.loads(saved.path.read_text())["turns"][-1]["content"] == "Which draft?"


@pytest.mark.parametrize(
    ("error", "expected"),
    [(ValueError("bug in scenario reply"), "error"), (AssertionError("asked the wrong question"), "fail")],
    ids=["bug", "assertion"],
)
def test_an_exception_in_a_reply_is_raised_and_recorded_as_the_tests_own(
    tmp_path: Path, error: Exception, expected: str
) -> None:
    """A reply's exception is never taken for a host error: the test sees it, and the result says how it ended."""
    results = tmp_path / "results"
    session = session_for(tmp_path, ScriptedHost([say("Which draft?")]), save=partial(write_result, results, "run-1"))

    def reply(_: str) -> str:
        raise error

    with pytest.raises(type(error), match=str(error)):
        session.run_multi_turn("save it", reply)

    (saved,) = load_results(results, "run-1")
    assert (saved.outcome, saved.failure_reason) == (expected, f"{type(error).__name__}: {error}")
    assert json.loads(saved.path.read_text())["session"]["traceback"].startswith("Traceback")


def test_recording_does_not_hide_a_storage_failure(tmp_path: Path) -> None:
    def fail(_: SessionResult) -> None:
        raise OSError("results disk full")

    with pytest.raises(OSError, match="results disk full"):
        session_for(tmp_path, ScriptedHost([say("Done.")]), save=fail).run_single_shot("save it")


def test_multi_turn_answers_questions_until_the_agent_makes_a_statement(tmp_path: Path) -> None:
    """The reply callback is consulted after each agent turn and its answers reach the agent as user turns."""
    host = ScriptedHost([say("Which craft?")], [say("Saved it.")])
    asked: list[str] = []

    def reply(message: str) -> str | None:
        asked.append(message)
        return "hello-world-craft" if message.endswith("?") else None

    result = session_for(tmp_path, host).run_multi_turn("save a craft", reply)

    assert asked == ["Which craft?", "Saved it."]
    assert [(t.role, t.content) for t in result.turns] == [
        ("user", "save a craft"),
        ("assistant", "Which craft?"),
        ("user", "hello-world-craft"),
        ("assistant", "Saved it."),
    ]
    assert host.conversation is not None
    assert host.conversation.messages == ["save a craft", "hello-world-craft"]
    assert result.failure_reason is None


def test_multi_turn_stops_at_the_turn_budget(tmp_path: Path) -> None:
    """An agent that never stops asking is cut off and reported, not left running."""
    host = ScriptedHost(*([say(f"Question {i}?")] for i in range(10)))

    result = session_for(tmp_path, host, max_turns=2).run_multi_turn("go", lambda _message: "again")

    assert (result.outcome, result.failure_reason) == ("max_turns_exceeded", "max_turns_exceeded")
    assert [t.content for t in result.turns if t.role == "user"] == ["go", "again"]
    assert host.conversation is not None and host.conversation.closed


def test_a_turn_that_reaches_the_deadline_is_a_timeout(tmp_path: Path) -> None:
    """The turns before the timeout are kept, and the conversation is still closed."""
    host = ScriptedHost([say("Starting."), HANG])

    result = session_for(tmp_path, host).run_single_shot("hang", timeout=0.3)

    assert (result.outcome, result.failure_reason) == ("timeout", "timeout")
    assert [t.content for t in result.turns] == ["hang", "Starting."]
    assert result.duration_seconds is not None and result.duration_seconds < 5
    assert host.conversation is not None and host.conversation.closed


def test_a_terminal_reply_cannot_succeed_after_the_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [time.monotonic()]
    monkeypatch.setattr(session_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    replied = []

    def reply(message: str) -> None:
        replied.append(message)
        clock[0] += 11

    result = session_for(tmp_path, ScriptedHost([say("Which Craft?")])).run_multi_turn("Save it", reply, timeout=10)

    assert replied == ["Which Craft?"]
    assert (result.outcome, result.failure_reason) == ("timeout", "timeout")


def test_a_host_error_during_a_turn_is_an_error_outcome(tmp_path: Path) -> None:
    host = ScriptedHost([say("Working."), RuntimeError("agent exited 1; stderr: native/agent.stderr.log")])

    result = session_for(tmp_path, host).run_single_shot("go")

    assert (result.outcome, result.failure_reason) == ("error", "agent exited 1; stderr: native/agent.stderr.log")
    assert [t.content for t in result.turns] == ["go", "Working."]


def test_a_host_timeout_before_the_deadline_is_an_error_with_its_reason(tmp_path: Path) -> None:
    """Only the session's own deadline makes a timeout. A proxy read timing out early is a host error."""
    host = ScriptedHost([say("Working."), TimeoutError("proxy read timed out after 5s")])

    result = session_for(tmp_path, host).run_single_shot("go", timeout=300)

    assert (result.outcome, result.failure_reason) == (
        "error",
        "timed out before the session deadline: TimeoutError: proxy read timed out after 5s",
    )


def test_turns_keep_the_order_the_host_emitted_them(tmp_path: Path) -> None:
    """Timestamps don't reorder turns, and one without a UTC offset doesn't stop the result from being built."""
    later = Turn(0, "2026-12-22T10:00:05+00:00", "assistant", "text", content="first")
    naive = Turn(0, "2026-12-22T10:00:00", "assistant", "text", content="second")

    result = session_for(tmp_path, ScriptedHost([Raw(later), Raw(naive)])).run_single_shot("go")

    assert [(t.id, t.content) for t in result.turns] == [(1, "go"), (2, "first"), (3, "second")]


@pytest.mark.parametrize(
    ("step", "outcome", "reason"),
    [
        ([say("done")], "error", "conversation cleanup failed: agent exited 2"),
        ([HANG], "timeout", "timeout"),
    ],
)
def test_a_cleanup_failure_is_reported_only_when_nothing_failed_first(
    tmp_path: Path, step: Step, outcome: str, reason: str
) -> None:
    host = ScriptedHost(step, close_error=RuntimeError("agent exited 2"))

    result = session_for(tmp_path, host).run_single_shot("go", timeout=0.3)

    assert (result.outcome, result.failure_reason) == (outcome, reason)


class ProcessGoneError(Exception):
    """Like psutil.NoSuchProcess: an Exception, not an OSError, so the session doesn't expect it from cleanup."""


def test_an_unexpected_cleanup_exception_reaches_the_test_after_the_result_is_saved(tmp_path: Path) -> None:
    """The exception isn't swallowed, and the session it ended is still saved, as an error, with its transcript."""
    results = tmp_path / "results"
    host = ScriptedHost([say("Done.")], close_error=ProcessGoneError("pid 4242 already exited"))

    with pytest.raises(ProcessGoneError):
        with session_for(tmp_path, host, save=partial(write_result, results, "run-1")) as session:
            session.run_single_shot("go")

    (saved,) = load_results(results, "run-1")
    assert saved.outcome == "error"
    assert (saved.failure_reason or "").endswith("ProcessGoneError: pid 4242 already exited")
    data = json.loads(saved.path.read_text())
    assert data["turns"][-1]["content"] == "Done."
    assert len(data["session"]["artifacts"]) == 1


def test_a_host_and_a_conversation_must_define_their_name_and_artifacts() -> None:
    """One that leaves either out fails when it is created, not later while a session saves its result."""

    # Each class leaves out a property, and creating it is the point of the test, so the type checker's objections
    # are expected.
    class Nameless(Host):  # pyright: ignore[reportImplicitAbstractClass]
        resolve_plugin = ScriptedHost.resolve_plugin
        prepare = ScriptedHost.prepare
        open = ScriptedHost.open

    class WithoutArtifacts(Conversation):  # pyright: ignore[reportImplicitAbstractClass]
        turn = ScriptedConversation.turn
        close = ScriptedConversation.close

    with pytest.raises(TypeError, match="name"):
        Nameless()  # pyright: ignore[reportAbstractUsage]
    with pytest.raises(TypeError, match="artifacts"):
        WithoutArtifacts()  # pyright: ignore[reportAbstractUsage]


def test_parallel_sessions_return_results_in_job_order(tmp_path: Path) -> None:
    """Each session runs in its own run, and results line up with the jobs, not completion order."""
    jobs = []
    for name in ("first", "second"):
        jobs.append((session_for(tmp_path / name, ScriptedHost([say(f"done {name}")])), f"do {name}"))

    results = run_parallel(jobs)

    assert [r.final_response() for r in results] == ["done first", "done second"]
    assert [r.initial_prompt for r in results] == ["do first", "do second"]


def test_parallel_sessions_must_not_share_a_run(tmp_path: Path) -> None:
    session = session_for(tmp_path, ScriptedHost([say("hi")]))

    with pytest.raises(ValueError, match="share an AgentRun"):
        run_parallel([(session, "a"), (session, "b")])


def test_an_unscripted_question_ends_the_session_with_its_own_outcome(tmp_path: Path) -> None:
    """The question becomes the failure reason, the turns so far are kept, and the conversation is closed."""
    question = "Keep and share, keep as a draft, or discard?"
    host = ScriptedHost([say("Drafted it.")], [say("Asking."), UnscriptedQuestionError(question)])

    result = session_for(tmp_path, host).run_multi_turn("capture this", lambda _: "carry on")

    assert (result.outcome, result.failure_reason) == ("unscripted_question", question)
    assert [t.content for t in result.turns] == ["capture this", "Drafted it.", "carry on", "Asking."]
    assert host.conversation is not None and host.conversation.closed


def test_a_seed_the_arm_cannot_set_up_ends_the_session_before_it_starts(tmp_path: Path) -> None:
    reason = "seed step `csp craft audit` is not available at this ref"
    host = ScriptedHost(open_error=SeedUnavailableError(reason))

    result = session_for(tmp_path, host).run_single_shot("capture this")

    assert (result.outcome, result.failure_reason) == ("seed_unavailable", reason)
    assert (result.turns, result.artifacts) == ([], [])


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        (ScriptedHost([say("Asking."), UnscriptedQuestionError("Which store?")]), "unscripted_question"),
        (ScriptedHost(open_error=SeedUnavailableError("no seed")), "seed_unavailable"),
        (ScriptedHost([say("Again?")]), "max_turns_exceeded"),
        (ScriptedHost([HANG]), "timeout"),
    ],
    ids=["unscripted_question", "seed_unavailable", "max_turns_exceeded", "timeout"],
)
def test_a_failing_scenario_assertion_keeps_an_early_ending(tmp_path: Path, host: ScriptedHost, expected: str) -> None:
    """A test that asserts after its session ended early still reports how the session ended."""
    results = tmp_path / "results"

    with pytest.raises(AssertionError):
        with session_for(tmp_path, host, max_turns=1, save=partial(write_result, results, "run-1")) as session:
            session.run_multi_turn("go", lambda _: "again", timeout=0.3)
            raise AssertionError("no draft was created")

    (saved,) = load_results(results, "run-1")
    assert saved.outcome == expected


def test_a_timed_out_session_whose_checks_all_pass_stays_a_timeout(tmp_path: Path) -> None:
    results = tmp_path / "results"
    host = ScriptedHost([say("Starting."), HANG])

    with session_for(tmp_path, host, save=partial(write_result, results, "run-1")) as session:
        outcome = session.run_single_shot("hang", timeout=0.3)
        checks = CheckCollector()
        checks.expect("said it was starting", "Starting." in [t.content for t in outcome.turns])
        record(results, "run-1", outcome, checks)

    (saved,) = load_results(results, "run-1")
    assert (saved.outcome, saved.failure_reason) == ("timeout", "timeout")
    assert json.loads(saved.path.read_text())["session"]["checks"][0]["status"] == "pass"
