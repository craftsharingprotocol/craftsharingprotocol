"""Named checks a test makes on a session, each recorded with its own status.

A test records each condition it verifies with `expect()` or `expect_block()`. A check that fails or raises is
recorded, and the checks after it still run, so one failure doesn't hide the rest. `finalize()` copies the checks
onto the session's result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from types import TracebackType
from typing import Literal

from csp_e2e.records import Category, Check, SessionResult


class CheckCollector:
    def __init__(self) -> None:
        self._checks: list[Check] = []

    def expect(
        self,
        name: str,
        condition: bool | Callable[[], bool],
        *,
        on_fail: Literal["fail", "warn"] = "fail",
        category: Category = "state",
    ) -> bool:
        """Record a check from a boolean or a callable, and return whether it held, so the test can branch on it.

        A callable that raises makes the check fail (or warn, with `on_fail="warn"`), with the exception as its
        details.
        """
        try:
            ok = bool(condition() if callable(condition) else condition)
            details = None
        except Exception as exc:
            ok, details = False, f"{type(exc).__name__}: {exc}"
        self._checks.append(Check(name, category, "pass" if ok else on_fail, details))
        return ok

    def expect_block(
        self, name: str, *, on_fail: Literal["fail", "warn"] = "fail", category: Category = "state"
    ) -> _ExpectBlock:
        """Record a check from the asserts in a `with` block. A failed assert or an exception doesn't propagate.

        An AssertionError's message becomes the check's details, and any other exception is recorded with its type.
        """
        return _ExpectBlock(self._checks, name, on_fail, category)

    def extend(self, checks: Iterable[Check]) -> None:
        """Append checks made elsewhere, such as a judge's verdicts."""
        self._checks.extend(checks)

    def finalize(self, result: SessionResult) -> None:
        """Copy the checks onto *result*, and decide pass or fail from them only if no outcome is recorded yet.

        So a session that ended early (`timeout`, `error`, `max_turns_exceeded`, `unscripted_question`,
        `seed_unavailable`) keeps its outcome and reason, and its checks never hide why it stopped. Otherwise the
        session fails if any check failed, and its failure reason names every failed check. A `warn` doesn't fail it.
        """
        result.checks = list(self._checks)
        if result.outcome is not None:
            return
        failed = [check.name for check in self._checks if check.status == "fail"]
        result.outcome = "fail" if failed else "pass"
        if failed:
            result.failure_reason = result.failure_reason or f"failed checks: {', '.join(failed)}"


class _ExpectBlock:
    """The `with` block from CheckCollector.expect_block(), which records one check when it exits.

    It is a class rather than a @contextmanager generator so that __exit__ is typed to return bool. Type checkers
    then know the block can swallow an exception, and don't mark the code after a `raise` inside it as unreachable.
    """

    def __init__(self, checks: list[Check], name: str, on_fail: Literal["fail", "warn"], category: Category) -> None:
        self._checks = checks
        self._name = name
        self._on_fail: Literal["fail", "warn"] = on_fail
        self._category: Category = category

    def __enter__(self) -> None:
        return None

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> bool:
        if exc is None:
            self._checks.append(Check(self._name, self._category, "pass"))
            return False
        if isinstance(exc, AssertionError):
            details = str(exc) or "assertion failed"
        elif isinstance(exc, Exception):
            details = f"{type(exc).__name__}: {exc}"
        else:  # KeyboardInterrupt, pytest.skip() and other BaseExceptions end the test, not just the check
            return False
        self._checks.append(Check(self._name, self._category, self._on_fail, details))
        return True
