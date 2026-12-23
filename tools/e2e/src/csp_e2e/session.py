"""One conversation loop for every agent host."""

from __future__ import annotations

import sys
import time
import traceback
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import TracebackType
from typing import Self

from csp_e2e.contracts import AgentRun
from csp_e2e.records import ENDED_EARLY, Outcome, SessionResult, Turn, now


def _summary(exc: BaseException) -> str:
    """The exception's type and message without its stack: a failure reason the report can group."""
    return "".join(traceback.format_exception_only(exc)).strip()


def _verdict(exc: BaseException) -> Outcome:
    """How an exception from the test's own code ends its session: a failed check, a skip, or an error."""
    # pytest is only a dev dependency, so its outcome classes are looked up rather than imported.
    outcomes = sys.modules.get("_pytest.outcomes")
    if outcomes is not None:
        if isinstance(exc, (outcomes.Skipped, outcomes.XFailed)):  # XFailed subclasses Failed, so it goes first
            return "skipped"
        if isinstance(exc, outcomes.Failed):
            return "fail"
    return "fail" if isinstance(exc, AssertionError) else "error"


class UnscriptedQuestionError(Exception):
    """The agent asked a question that no scripted reply answers.

    The session ends with outcome `unscripted_question`, and the question text becomes the failure reason.
    """


class SeedUnavailableError(Exception):
    """The scenario's seed cannot be set up for this arm.

    The session ends with outcome `seed_unavailable`, which is reported on its own and not counted as a failure.
    """


class AgentSession:
    def __init__(
        self,
        test_name: str,
        run: AgentRun,
        *,
        run_id: str,
        max_turns: int = 20,
        save: Callable[[SessionResult], object] | None = None,
    ) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be positive")
        self.test_name = test_name
        self.run = run
        self.run_id = run_id
        self.max_turns = max_turns
        self._save = save
        self._result: SessionResult | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        if self._result is None or self._save is None:
            return
        if exc is not None and self._result.outcome not in ENDED_EARLY:
            self._result.outcome = _verdict(exc)
            # The failed checks record() named say more than the assertion that followed them, so they are kept.
            self._result.failure_reason = self._result.failure_reason or _summary(exc)
            if self._result.outcome != "skipped":
                self._result.traceback = "".join(traceback.format_exception(exc_type, exc, tb))
        self._save(self._result)

    def run_single_shot(self, prompt: str, *, timeout: float = 300.0) -> SessionResult:
        return self._run(prompt, None, timeout=timeout)

    def run_multi_turn(
        self, prompt: str, reply: Callable[[str], str | None], *, timeout: float = 180.0
    ) -> SessionResult:
        return self._run(prompt, reply, timeout=timeout)

    def _run(self, prompt: str, reply: Callable[[str], str | None] | None, *, timeout: float) -> SessionResult:
        started_at, started = now(), time.monotonic()
        deadline = started + timeout
        turns: list[Turn] = []
        outcome: Outcome | None = None
        failure: str | None = None
        trace: str | None = None
        reply_error: BaseException | None = None
        conversation = None
        artifacts: list[str] = []
        try:
            conversation = self.run.host.open(self.run, multi_turn=reply is not None)
            message = prompt
            for index in range(self.max_turns):
                turns.append(Turn.for_user(0, message))
                first = len(turns)
                conversation.turn(message, deadline=deadline, emit=turns.append)
                text = "\n".join(
                    t.content for t in turns[first:] if t.role == "assistant" and t.type == "text" and t.content
                )
                try:
                    answer = reply(text) if reply and text else None
                except BaseException as exc:
                    # The scenario's code failed, not the host. Classify it as a test's exception, so the host
                    # handlers below don't take it for a host error, and re-raise it once the result is saved.
                    reply_error = exc
                    outcome, failure, trace = _verdict(exc), _summary(exc), "".join(traceback.format_exception(exc))
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("session deadline exceeded")
                if answer is None:
                    break
                if index == self.max_turns - 1:
                    outcome, failure = "max_turns_exceeded", "max_turns_exceeded"
                    break
                message = answer
        except TimeoutError as exc:
            if time.monotonic() >= deadline:
                outcome, failure = "timeout", "timeout"
            else:
                # A host's own read or lock timeout, such as a proxy read, and not the session running out of time.
                outcome, failure = "error", f"timed out before the session deadline: {_summary(exc)}"
        except UnscriptedQuestionError as exc:
            outcome, failure = "unscripted_question", str(exc)
        except SeedUnavailableError as exc:
            outcome, failure = "seed_unavailable", str(exc)
        except (OSError, RuntimeError, ValueError) as exc:
            outcome, failure = "error", str(exc)
        except BaseException as exc:
            outcome, failure, trace = "error", _summary(exc), "".join(traceback.format_exception(exc))
            raise
        finally:
            try:
                if conversation is not None:
                    try:
                        conversation.close()
                    except (OSError, RuntimeError) as exc:
                        if outcome is None:
                            outcome, failure = "error", f"conversation cleanup failed: {exc}"
            finally:
                # Any other cleanup exception is not caught: it propagates once the result is saved, and __exit__
                # records it as the session's error. Errors a host expects while cleaning up are its own to handle.
                if conversation is not None:
                    artifacts = list(conversation.artifacts)
                # Turns stay in the order the host emitted them; that order is the conversation's.
                self._result = SessionResult(
                    session_id=str(uuid.uuid4()),
                    test_name=self.test_name,
                    initial_prompt=prompt,
                    started_at=started_at,
                    run_id=self.run_id,
                    ended_at=now(),
                    duration_seconds=round(time.monotonic() - started, 2),
                    outcome=outcome,
                    failure_reason=failure,
                    turns=[replace(turn, id=index) for index, turn in enumerate(turns, start=1)],
                    host=self.run.host.name,
                    artifacts=artifacts,
                    traceback=trace,
                )
                if self._save is not None:
                    self._save(self._result)
        if reply_error is not None:
            raise reply_error
        return self._result


def run_parallel(jobs: Sequence[tuple[AgentSession, str]], *, timeout: float = 300.0) -> list[SessionResult]:
    if len({id(session.run) for session, _ in jobs}) != len(jobs):
        raise ValueError("parallel sessions must not share an AgentRun")
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = [pool.submit(session.run_single_shot, prompt, timeout=timeout) for session, prompt in jobs]
        return [future.result() for future in futures]
