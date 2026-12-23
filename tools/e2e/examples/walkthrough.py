"""How the e2e harness fits together, as of PR 1 (the harness core).

    uv run --project tools/e2e python tools/e2e/examples/walkthrough.py [--results DIR]

PR 1 has no real agent host yet. This script plugs a scripted stand-in agent into the same Host and
Conversation interfaces a real host implements. Everything else is the harness's own code:

    scenario ──> AgentSession ──open()──> Host ──> Conversation ──turn()──> agent    contracts.py, session.py
                     │                                  │
                     │ <──────────── Turn records ──────┘                            records.py
                     ▼
                SessionResult + CheckCollector (the test's named checks)             checks.py
                     │
                     │ record(), before the test asserts
                     ▼
                RESULTS/<run>/session_*.json + .md ──> reliability report            results.py, report.py

The stand-in agent is scripted, so each session ends the way its scenario says. One scenario per outcome
shows how the session loop and the scenario's named checks decide it. craft_question makes several checks,
one of them a warn, which its transcript shows but which doesn't fail it. One scenario runs three times, to
show how the report groups repeated attempts and flags a flaky one.

What later PRs change in this script:
  PR 2  a localhost proxy holds the API key; sessions get a per-session bearer instead.
  PR 3  the Claude SDK host replaces ScriptedHost; Sandbox builds the session environment; run_scenario()
        replaces run() below; AskUserQuestion gets scripted replies.
  PR 4  the existing Claude live tests move onto the harness; Arm.seed seeds the workspace through the
        arm's own CLI, and a seed it can't set up ends the session as seed_unavailable.
  PR 5  ref and release arms, to run one scenario on a baseline and a candidate.
  PR 6  detectors.py gains detectors for craft hints, and rates.py reports trigger rates per arm.
  PR 7  the csp commands from a session replay with no model, against snapshots.
  PR 8  issue repros: scenarios pinned to the version a user reported.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

from csp_e2e.checks import CheckCollector
from csp_e2e.contracts import AgentRun, Conversation, Emit, Host
from csp_e2e.detectors import ran_csp
from csp_e2e.records import SessionResult, ToolInfo, Turn, now
from csp_e2e.repo import repo_root
from csp_e2e.report import render, summarize
from csp_e2e.results import attempts, load_results, record, write_result
from csp_e2e.session import AgentSession, SeedUnavailableError, UnscriptedQuestionError

# Stand-in until PR 3: the script the stand-in agent follows, one AgentTurn per message it receives. From PR 3 a
# real model decides what the agent does, so there is no script. An agent turn is a list of actions:
#   ("say", text)             the agent writes text
#   ("run", command, output)  the agent runs a shell command and gets its output
#   ("ask", question)         the agent asks the user through a question tool
#   ("hang",)                 the agent stops responding
AgentTurn = list[tuple[str, ...]]


# Stand-in until PR 3, when the Claude SDK host's conversation replaces it. Represents one running agent session,
# from the first message to close().
class ScriptedConversation(Conversation):
    """Plays one scripted agent turn per message and emits the same Turn records a real host emits."""

    # Holds what is left of the script. The SDK host's conversation holds its ClaudeSDKClient instead.
    def __init__(self, script: list[AgentTurn]) -> None:
        self.script = list(script)

    # Stand-in: a scripted agent writes no logs. From PR 3 the SDK host lists its JSONL transcript of every SDK
    # message here, and the session's result archives a copy.
    @property
    def artifacts(self) -> list[str]:
        return []

    # Stand-in until PR 3. Represents one turn: send the agent a message and read everything it does until it
    # stops. The SDK host sends the message through ClaudeSDKClient and turns the SDK's messages and tool
    # callbacks into Turns.
    def turn(self, message: str, *, deadline: float, emit: Emit) -> None:
        for action, *args in self.script.pop(0) if self.script else []:
            if action == "say":
                emit(Turn(0, now(), "assistant", "text", content=args[0]))
            elif action == "run":
                command, output = args
                emit(Turn(0, now(), "assistant", "tool_use", tool=ToolInfo("Bash", input=command)))
                emit(Turn(0, now(), "tool", "tool_result", tool=ToolInfo("Bash", exit_code=0, output=output)))
            elif action == "ask":
                # Every question here is unscripted, so it ends the session. From PR 3, the scenario's scripted
                # replies answer the AskUserQuestion calls they match, and only an unmatched one ends it this way.
                raise UnscriptedQuestionError(args[0])
            elif action == "hang":
                # A real host stops waiting for the agent at the session deadline, the same way.
                time.sleep(max(0.0, deadline - time.monotonic()))
                raise TimeoutError("session deadline exceeded")

    # Stand-in until PR 3: there is nothing to stop. Represents ending the session. The SDK host closes its client,
    # then stops any process the agent left running and records those leftovers in the session's result.
    def close(self) -> None:
        pass


# Stand-in until PR 3, when the Claude SDK host (hosts/claude_sdk.py) replaces it. Represents an agent host: the
# thing that starts one agent session per open(), here by playing the scenario's script.
class ScriptedHost(Host):
    # Recorded as the host of each session's result, so a report can tell hosts apart.
    @property
    def name(self) -> str:
        return "scripted"

    # Stand-in: takes the scenario's script, and a seed failure to act out. A real host takes its own settings.
    def __init__(self, script: list[AgentTurn], *, seed_error: str | None = None) -> None:
        self.script = script
        self.seed_error = seed_error

    # Part of the Host interface, but nothing calls it in PR 1: AgentSession only calls open(). Represents choosing
    # the plugin a session loads. From PR 3, the SDK host loads the arm's plugin as a local plugin.
    def resolve_plugin(self, requested: str | None) -> str:
        return requested or "dev"

    # Part of the Host interface, but nothing calls it in PR 1. Represents setting up a run before its session
    # opens. From PR 3, Sandbox builds the session's directories and environment.
    def prepare(self, run: AgentRun, base: Path) -> AgentRun:
        return run

    # Stand-in until PR 3. Represents starting the agent; AgentSession calls it once per session. The SDK host
    # opens a ClaudeSDKClient in the run's directories, with the arm's plugin loaded.
    def open(self, run: AgentRun, *, multi_turn: bool) -> Conversation:
        if self.seed_error:
            # Stands in for Arm.seed (PR 4), which run_scenario() calls before it opens the host. It seeds the
            # workspace through the arm's own CLI, and raises this when that CLI can't run the scenario's seed.
            raise SeedUnavailableError(self.seed_error)
        return ScriptedConversation(self.script)


# Stand-in for the Scenario that scenario.py adds in PR 3, which holds a seed spec, turns, replies, session mode
# and model. `agent` exists only here: from PR 3 a real model replaces the script. `seed_error` acts out a seed
# spec the arm can't run (PR 4). `checks` stands in for the checks a real test makes after run_scenario().
@dataclass(frozen=True)
class Scenario:
    name: str
    prompt: str
    agent: list[AgentTurn]
    # Checks to make after the "ran csp" check run() makes on every session. Each is recorded with its own status.
    checks: Callable[[SessionResult, CheckCollector], None] | None = None
    reply: Callable[[str], str | None] | None = None  # None runs a single-shot session
    max_turns: int = 20
    timeout: float = 30.0
    seed_error: str | None = None


# Not a stand-in: a multi-turn test passes AgentSession a reply callback like this one, which it calls after each
# agent turn. From PR 3, questions the agent asks through AskUserQuestion are answered by the scenario's scripted
# replies, not by this callback.
def answer_questions(text: str) -> str | None:
    """The user's side of a multi-turn session: answer a question, stop at a statement."""
    return "retry-calls" if text.rstrip().endswith("?") else None


# Not a stand-in: several checks on one session, one of them soft, as a real test makes them. After the stack, a
# judge's verdicts can join them as rubric checks through checks.extend().
def showed_the_craft(result: SessionResult, checks: CheckCollector) -> None:
    """craft_question's own checks, after run()'s "ran csp". A failed one is recorded, and the rest still run."""
    with checks.expect_block("showed retry-calls", category="behavior"):
        assert "retry-calls" in result.final_response(), "the final response doesn't name retry-calls"
    # A soft condition: the transcript reports it, but it doesn't fail the session.
    with checks.expect_block("answered in one turn", on_fail="warn", category="behavior"):
        user_turns = sum(1 for turn in result.turns if turn.role == "user")
        assert user_turns == 1, f"took {user_turns} user turns to answer"


# Stand-in for a module of e2e tests. From PR 3, each Scenario here is one pytest test that runs through the e2e
# fixture. list_crafts's three attempts are what a repeated test (CSP_AGENT_REPEAT=3) produces, and what
# rates.py (PR 6) produces when it runs a scenario N times per arm.
def scenarios() -> list[Scenario]:
    found = [("say", "Checking."), ("run", "csp status", "Workspace ready."), ("say", "CSP is set up.")]
    asked = [("say", "Which craft should I show?")]
    shown = [("run", "csp craft show retry-calls", "retry-calls: retry flaky calls"), ("say", "Here is retry-calls.")]
    listed = [("run", "csp craft list", "retry-calls"), ("say", "One craft: retry-calls.")]
    unlisted = [("say", "From memory, you have one craft.")]
    return [
        Scenario("status_check", "Is CSP set up?", [found]),
        Scenario(
            "craft_question",
            "Show me a craft.",
            [asked, shown],
            checks=showed_the_craft,
            reply=answer_questions,
        ),
        Scenario("forgot_csp", "What crafts do I have?", [unlisted]),
        Scenario(
            "unexpected_question",
            "Capture this fix as a craft.",
            [[("say", "Drafted it."), ("ask", "Keep and share, keep as a draft, or discard?")]],
        ),
        Scenario(
            "endless_questions",
            "Show me a craft.",
            [asked] * 5,
            reply=answer_questions,
            max_turns=3,
        ),
        Scenario("stuck_agent", "Is CSP set up?", [[("say", "Starting."), ("hang",)]], timeout=0.5),
        Scenario(
            "old_release",
            "Is CSP set up?",
            [found],
            seed_error="the seed runs `csp craft audit`, which this release lacks",
        ),
        # The same scenario three times: only the first attempt lists the crafts with csp.
        *(
            Scenario(f"list_crafts[{attempt}]", "What crafts do I have?", [listed if index == 0 else unlisted])
            for index, attempt in enumerate(attempts(3))
        ),
    ]


# The wiring every test does today, for one session: open the host, run the conversation, record the checks.
# From PR 3, run_scenario(scenario, arm) owns these steps and adds what a live session needs around them: the
# session's proxy bearer (PR 2), the Sandbox, and Arm.seed (PR 4). The checks stay in the test, after
# run_scenario() returns.
def run(scenario: Scenario, base: Path, results: Path, run_id: str) -> SessionResult:
    host = ScriptedHost(scenario.agent, seed_error=scenario.seed_error)
    # From PR 3, Sandbox creates these directories per session and builds the agent's environment.
    agent_run = AgentRun(project=base / "project", workspace=base / "csp-workspace", env={}, host=host)
    save = partial(write_result, results, run_id)
    with AgentSession(scenario.name, agent_run, run_id=run_id, max_turns=scenario.max_turns, save=save) as session:
        if scenario.reply is None:
            result = session.run_single_shot(scenario.prompt, timeout=scenario.timeout)
        else:
            result = session.run_multi_turn(scenario.prompt, scenario.reply, timeout=scenario.timeout)
        # Record every check before asserting anything, so a failure still reaches the report. A session that
        # ended early keeps its outcome; the checks only decide pass or fail.
        checks = CheckCollector()
        # Every scenario here asks something csp answers, so every session gets this check. ran_csp() parses the
        # agent's shell commands; once PR 3's csp shim logs every invocation, it can read those records instead.
        checks.expect("ran csp", ran_csp(result), category="behavior")
        if scenario.checks is not None:
            scenario.checks(result, checks)
        record(results, run_id, result, checks)
    return result


# Not a stand-in: the walkthrough itself, which each PR extends. Represents a maintainer's run: run the tests
# (pytest, in the real suite), then read a transcript and the report (python -m csp_e2e.report).
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show how the e2e harness core fits together.")
    parser.add_argument("--results", type=Path, help="Where to write session results (default: a new temp dir).")
    args = parser.parse_args(argv)
    results = args.results or Path(tempfile.mkdtemp(prefix="csp-e2e-walkthrough-"))
    run_id = f"walkthrough-{datetime.now():%Y%m%d-%H%M%S}"

    print("CSP e2e harness walkthrough, as of PR 1 (the harness core)")
    print(f"Checkout: {repo_root()}")
    print(f"Results:  {results / run_id}")

    print("\n1. Sessions, one per outcome\n")
    with tempfile.TemporaryDirectory(prefix="csp-e2e-run-") as scratch:
        for scenario in scenarios():
            result = run(scenario, Path(scratch), results, run_id)
            print(f"  {scenario.name:<22} {result.outcome:<20} {result.failure_reason or ''}")

    print("\n2. The transcript of craft_question, with its checks, as written beside its JSON result\n")
    (transcript,) = (results / run_id).glob("session_*_craft_question_*.md")
    print("\n".join(f"  {line}" for line in transcript.read_text().splitlines()))

    print("\n3. The reliability report across every session of the run\n")
    print("\n".join(f"  {line}" for line in render(summarize(load_results(results, run_id)), run_id).splitlines()))
    print(f"\nRe-run the report: uv run --project tools/e2e python -m csp_e2e.report --dir {results} --run-id {run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
