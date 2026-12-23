"""Transcript records for an agent session: typed turns, named checks and one result per run."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

Outcome = Literal[
    "pass", "fail", "error", "timeout", "max_turns_exceeded", "unscripted_question", "seed_unavailable", "skipped"
]

# Outcomes a session ends with when it can't run to its verdict: the session driver records these, and `skipped`
# comes from a test that called pytest.skip() or pytest.xfail(). A scenario's verdict never replaces one.
ENDED_EARLY: frozenset[str] = frozenset(
    ("error", "timeout", "max_turns_exceeded", "unscripted_question", "seed_unavailable", "skipped")
)


def now() -> str:
    return datetime.now().astimezone().isoformat()


@dataclass
class ToolInfo:
    name: str
    input: str | None = None
    exit_code: int | None = None
    output: str | None = None
    native_name: str | None = None


@dataclass(frozen=True)
class Turn:
    id: int
    timestamp: str
    role: Literal["user", "assistant", "tool"]
    type: Literal["text", "tool_use", "tool_result"]
    content: str | None = None
    tool: ToolInfo | None = None

    @classmethod
    def for_user(cls, id: int, prompt: str) -> Turn:
        return cls(id=id, timestamp=now(), role="user", type="text", content=prompt)


# `warn` marks a soft condition: it is reported, and it doesn't fail the session.
Status = Literal["pass", "fail", "warn"]
# `rubric`: a judge's criterion. `state`: what the session left behind, such as a saved craft. `behavior`: what
# the agent did, such as running csp.
Category = Literal["rubric", "state", "behavior"]


@dataclass(frozen=True)
class Check:
    """One named condition a test verified, recorded by a CheckCollector."""

    name: str
    category: Category
    status: Status
    details: str | None = None


@dataclass
class SessionResult:
    session_id: str
    test_name: str
    initial_prompt: str
    started_at: str
    run_id: str
    ended_at: str | None = None
    duration_seconds: float | None = None
    outcome: Outcome | None = None
    failure_reason: str | None = None
    turns: list[Turn] = field(default_factory=list)
    host: str | None = None
    artifacts: list[str] = field(default_factory=list)
    # Artifacts the host listed that were missing or not regular files, so they could not be archived.
    missing_artifacts: list[str] = field(default_factory=list)
    # The full stack of the exception that ended the session, when one did. failure_reason holds its one-line form.
    traceback: str | None = None
    # The named checks the test made, in order, copied here by CheckCollector.finalize().
    checks: list[Check] = field(default_factory=list)

    def tool_inputs(self) -> list[str]:
        """Every tool_use input in the transcript, in order."""
        return [t.tool.input for t in self.turns if t.type == "tool_use" and t.tool and t.tool.input]

    def final_response(self) -> str:
        """The assistant's text after its last tool call."""
        last_tool = max((i for i, t in enumerate(self.turns) if t.type == "tool_use" or t.role == "user"), default=-1)
        parts = [
            t.content for t in self.turns[last_tool + 1 :] if t.role == "assistant" and t.type == "text" and t.content
        ]
        return "\n\n".join(parts)
