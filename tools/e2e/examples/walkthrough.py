"""How the e2e harness fits together, as of PR 2 (the auth proxy).

    uv run --project tools/e2e python tools/e2e/examples/walkthrough.py [--results DIR] [--live [anthropic|openrouter]]

The agent is a scripted stand-in until PR 3 adds a real agent host. It plugs into the same Host and
Conversation interfaces a real host implements, and its script decides everything it does. Its model calls go
through the proxy, by default to a stand-in Messages API, so the script needs no model, API key or network.
With --live they reach a real API (see Live runs below), but the agent stays scripted and the replies go
unread. Everything else is the harness's own code:

    scenario ──> AgentSession ──open()──> Host ──> Conversation ──turn()──> agent    contracts.py, session.py
                     │                                  │                     │
                     │ <──────────── Turn records ──────┘                     │ model calls, with   records.py
                     ▼                                                        ▼ the session's bearer
                SessionResult + CheckCollector (the test's named checks)   AuthProxy ──real key──> API
                     │                                                        │      checks.py, proxy.py
                     │ record(), before the test asserts                      ▼
                     ▼                                                   proxy.jsonl
                RESULTS/<run>/session_*.json + .md ──> reliability report            results.py, report.py

What PR 2 adds: each session is registered with a localhost AuthProxy before its host opens, and gets a random
bearer of its own. The agent's environment holds only the proxy's URL and that bearer. The proxy swaps the
bearer for the real key, read from the 0600 file that CSP_E2E_LLM_PROVIDER_KEY_FILE names, lets the session
call only its pinned models, and logs each call's route, model, status, tokens and its own overhead. The bearer
is revoked when the session closes, so anything the agent left running can't spend.

Live runs: --live sends the model calls to Anthropic's Messages API, and --live openrouter to OpenRouter's
Anthropic-compatible one. Either way the key comes from the file CSP_E2E_LLM_PROVIDER_KEY_FILE names; without
--live, the key is a dummy. A live run makes a dozen or so short model calls. It stops after the first one if
that call fails in a way every later call would: the API refuses the key, its account (credits, model access)
or the request, or the proxy can't connect at all.

The stand-in agent is scripted, so each session ends the way its scenario says. One scenario per outcome
shows how the session loop and the scenario's named checks decide it. craft_question makes several checks,
one of them a warn, which its transcript shows but which doesn't fail it. One scenario runs three times, to
show how the report groups repeated attempts and flags a flaky one.

What later PRs change in this script:
  PR 3  the Claude SDK host replaces ScriptedHost, so a real claude makes the model calls; Sandbox builds the
        session environment; run_scenario() replaces run() below, bearer and all; AskUserQuestion gets
        scripted replies.
  PR 4  the existing Claude live tests move onto the harness; Arm.seed seeds the workspace through the
        arm's own CLI, and a seed it can't set up ends the session as seed_unavailable.
  PR 5  ref and release arms, to run one scenario on a baseline and a candidate.
  PR 6  detectors.py gains detectors for craft hints, and rates.py reports trigger rates per arm, with each
        session's tokens from the proxy log.
  PR 7  the csp commands from a session replay with no model, against snapshots.
  PR 8  issue repros: scenarios pinned to the version a user reported.
"""

from __future__ import annotations

import argparse
import asyncio
import http.client
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from aiohttp import web
from multidict import CIMultiDict

from csp_e2e.checks import CheckCollector
from csp_e2e.contracts import AgentRun, Conversation, Emit, Host
from csp_e2e.detectors import ran_csp
from csp_e2e.proxy import KEY_FILE_ENV, UPSTREAMS, AuthProxy, KeyFileError, ProxySession, Upstream
from csp_e2e.records import SessionResult, ToolInfo, Turn, now
from csp_e2e.repo import repo_root
from csp_e2e.report import render, summarize
from csp_e2e.results import attempts, load_results, record, write_result
from csp_e2e.session import AgentSession, SeedUnavailableError, UnscriptedQuestionError

T = TypeVar("T")

# Not a stand-in: each model alias the agent CLI accepts is pinned to one model ID, through
# ANTHROPIC_DEFAULT_<ALIAS>_MODEL, and the sonnet pin is the session's own model. A session's bearer may call these
# and nothing else. OpenRouter names the same models its own way. The stand-in API uses Anthropic's names.
MODEL_PINS = {
    "anthropic": {"sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6", "haiku": "claude-haiku-5-5"},
    "openrouter": {
        "sonnet": "anthropic/claude-sonnet-5.6",
        "opus": "anthropic/claude-opus-5.6",
        "haiku": "anthropic/claude-haiku-5.5",
    },
}
# Stand-in: the key the offline walkthrough gives the proxy, which the stand-in API accepts. With --live, and in
# live runs from PR 3, the proxy reads the real key from the file CSP_E2E_LLM_PROVIDER_KEY_FILE names.
DUMMY_KEY = "walkthrough-dummy-key"

# Stand-in until PR 3: the script the stand-in agent follows, one AgentTurn per message it receives. From PR 3 a
# real model decides what the agent does, so there is no script. An agent turn is a list of actions:
#   ("say", text)             the agent writes text
#   ("run", command, output)  the agent runs a shell command and gets its output
#   ("ask", question)         the agent asks the user through a question tool
#   ("hang",)                 the agent stops responding
AgentTurn = list[tuple[str, ...]]


# Stand-in until PR 3, when a real claude makes these calls itself. Represents an agent's model call: it goes to
# ANTHROPIC_BASE_URL, the proxy, with ANTHROPIC_AUTH_TOKEN, the session's bearer, the way Claude Code sends it.
def call_model(env: dict[str, str], model: str, message: str, *, timeout: float) -> None:
    """Make one streamed Messages API call. The script decides what the agent does, so the reply goes unread."""
    url = urlsplit(env["ANTHROPIC_BASE_URL"])
    # The reply goes unread, so with --live a short answer at low effort keeps each call cheap.
    body = {
        "model": model,
        "max_tokens": 1024,
        "stream": True,
        "system": "Reply in one short sentence.",
        "output_config": {"effort": "low"},
        "messages": [{"role": "user", "content": message}],
    }
    headers = {
        "authorization": f"Bearer {env['ANTHROPIC_AUTH_TOKEN']}",
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    connection = http.client.HTTPConnection(url.hostname or "", url.port, timeout=max(timeout, 0.1))
    try:
        connection.request("POST", "/v1/messages?beta=true", json.dumps(body), headers)
        response = connection.getresponse()
        reply = response.read()
    except http.client.HTTPException as exc:
        # A reply cut off mid-stream (IncompleteRead) or malformed. Raised as RuntimeError, a failed call the session
        # loop expects, so it ends the session as `error` and the run goes on.
        raise RuntimeError(f"the API's reply was cut off or malformed: {exc!r}") from exc
    finally:
        connection.close()
    if response.status != 200:
        # The session loop ends the session as `error`, with this as its reason.
        try:
            detail = json.loads(reply)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = reply[:200].decode(errors="replace")
        raise RuntimeError(f"API error {response.status}: {detail}")


# Stand-in until PR 3, when the Claude SDK host's conversation replaces it. Represents one running agent session,
# from the first message to close().
class ScriptedConversation(Conversation):
    """Plays one scripted agent turn per message and emits the same Turn records a real host emits."""

    # Holds what is left of the script, and the environment and model the agent calls with. The SDK host's
    # conversation holds its ClaudeSDKClient instead, started with that environment.
    def __init__(self, script: list[AgentTurn], env: dict[str, str], model: str) -> None:
        self.script = list(script)
        self.env = env
        self.model = model

    # Stand-in: a scripted agent writes no logs. From PR 3 the SDK host lists its JSONL transcript of every SDK
    # message here, and the session's result archives a copy.
    @property
    def artifacts(self) -> list[str]:
        return []

    # Stand-in until PR 3. Represents one turn: send the agent a message and read everything it does until it
    # stops. Like a real agent's turn, it starts with a model call through the proxy. The SDK host sends the
    # message through ClaudeSDKClient and turns the SDK's messages and tool callbacks into Turns.
    def turn(self, message: str, *, deadline: float, emit: Emit) -> None:
        call_model(self.env, self.model, message, timeout=deadline - time.monotonic())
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

    # Stand-in: takes the scenario's script, the model the agent calls, and a seed failure to act out. A real host
    # takes its own settings.
    def __init__(self, script: list[AgentTurn], *, model: str, seed_error: str | None = None) -> None:
        self.script = script
        self.model = model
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
    # opens a ClaudeSDKClient in the run's directories, with the arm's plugin loaded and the run's environment.
    def open(self, run: AgentRun, *, multi_turn: bool) -> Conversation:
        if self.seed_error:
            # Stands in for Arm.seed (PR 4), which run_scenario() calls before it opens the host. It seeds the
            # workspace through the arm's own CLI, and raises this when that CLI can't run the scenario's seed.
            raise SeedUnavailableError(self.seed_error)
        return ScriptedConversation(self.script, run.env, self.model)


# Stand-in for the Messages API, so the walkthrough needs no key or network; --live uses the real API, and the
# proxy's own tests use tests/fake_upstream.py. Answers POST /v1/messages with a short SSE stream that reports
# usage, and keeps the path and headers of each request, to show what the proxy sent upstream.
class StandInApi:
    def __init__(self) -> None:
        self.base_url = ""
        self.received: list[tuple[str, CIMultiDict[str]]] = []
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/v1/messages", self._messages)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        host, port = self._runner.addresses[0][:2]
        self.base_url = f"http://{host}:{port}"

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _messages(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.received.append((request.path_qs, request.headers.copy()))
        usage = {"input_tokens": len(body) // 4, "output_tokens": 1}
        message = {"id": "msg_walkthrough", "type": "message", "role": "assistant", "content": [], "usage": usage}
        events = [
            {"type": "message_start", "message": {**message, "model": json.loads(body)["model"]}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "OK."}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 12}},
            {"type": "message_stop"},
        ]
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        for event in events:
            await response.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
        await response.write_eof()
        return response


# Stand-in for the Scenario that scenario.py adds in PR 3, which holds a seed spec, turns, replies, session mode
# and model. `agent` exists only here: from PR 3 a real model replaces the script. `seed_error` acts out a seed
# spec the arm can't run (PR 4). `checks` stands in for the checks a real test makes after run_scenario().
# `agent_model` acts out an agent that calls a model of its own choosing instead of the session's.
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
    agent_model: str | None = None  # None: the session's own model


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
        # The agent calls a model that no alias pins, such as a nested runner's built-in default.
        Scenario("unpinned_model", "Audit my drafts.", [found], agent_model="claude-opus-4-1"),
        # The same scenario three times: only the first attempt lists the crafts with csp.
        *(
            Scenario(f"list_crafts[{attempt}]", "What crafts do I have?", [listed if index == 0 else unlisted])
            for index, attempt in enumerate(attempts(3))
        ),
    ]


# Not a stand-in, except for the stand-in API it fronts without --live: the AuthProxy serving from an event loop
# on a thread of its own. The session loop is synchronous and blocks while the agent waits for a model call, so
# the proxy can't share its thread. register() and revoke() run on the proxy's loop too, so all proxy state stays
# on one thread. PR 3's run_scenario() takes this over.
class ProxyThread:
    # `live` names the real upstream (a key of UPSTREAMS); None puts the stand-in API behind the proxy.
    def __init__(self, log_path: Path, *, live: str | None) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="csp-e2e-proxy", daemon=True)
        self._thread.start()
        self.pins = MODEL_PINS[live or "anthropic"]
        self.main_model = self.pins["sonnet"]
        self.api: StandInApi | None = None
        try:
            if live:
                upstream = UPSTREAMS[live]
            else:
                self.api = api = StandInApi()
                self._run(api.start())
                upstream = Upstream("the stand-in API", api.base_url)
            self.proxy = AuthProxy(upstream=upstream, log_path=log_path)
            # start() reads the key first, so a missing, unsafe or wrong-service key fails here, before the proxy
            # listens.
            self._run(self.proxy.start())
        except BaseException:
            self._stop()
            raise

    def __enter__(self) -> ProxyThread:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._run(self.proxy.close())
        self._stop()

    def _stop(self) -> None:
        if self.api is not None:
            self._run(self.api.close())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()

    def register(self, name: str) -> ProxySession:
        return self._call(self.proxy.register, main_model=self.main_model, alias_map=self.pins, name=name)

    def revoke(self, session: ProxySession) -> None:
        self._call(self.proxy.revoke, session)

    # The agent's auth and model settings. From PR 3, Sandbox builds the whole environment from an allowlist.
    def agent_env(self, session: ProxySession) -> dict[str, str]:
        pins = {f"ANTHROPIC_DEFAULT_{alias.upper()}_MODEL": model for alias, model in self.pins.items()}
        return {"ANTHROPIC_BASE_URL": self.proxy.base_url, "ANTHROPIC_AUTH_TOKEN": session.bearer, **pins}

    def _run(self, coroutine: Coroutine[Any, Any, T]) -> T:
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    def _call(self, function: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        async def on_loop() -> T:
            return function(*args, **kwargs)

        return self._run(on_loop())


# The wiring every test does today, for one session: register a proxy bearer, open the host, run the conversation,
# revoke the bearer, record the checks. From PR 3, run_scenario(scenario, arm) owns these steps and adds what a
# live session needs around them: the Sandbox, and Arm.seed (PR 4). The checks stay in the test, after
# run_scenario() returns.
def run(
    scenario: Scenario, base: Path, results: Path, run_id: str, proxy: ProxyThread
) -> tuple[SessionResult, ProxySession]:
    access = proxy.register(scenario.name)
    model = scenario.agent_model or proxy.main_model
    host = ScriptedHost(scenario.agent, model=model, seed_error=scenario.seed_error)
    # From PR 3, Sandbox creates these directories per session and builds the agent's environment.
    env = proxy.agent_env(access)
    agent_run = AgentRun(project=base / "project", workspace=base / "csp-workspace", env=env, host=host)
    save = partial(write_result, results, run_id)
    with AgentSession(scenario.name, agent_run, run_id=run_id, max_turns=scenario.max_turns, save=save) as session:
        try:
            if scenario.reply is None:
                result = session.run_single_shot(scenario.prompt, timeout=scenario.timeout)
            else:
                result = session.run_multi_turn(scenario.prompt, scenario.reply, timeout=scenario.timeout)
        finally:
            # The bearer dies with the session, however the session ended, so nothing it left running can spend.
            proxy.revoke(access)
        # Record every check before asserting anything, so a failure still reaches the report. A session that
        # ended early keeps its outcome; the checks only decide pass or fail.
        checks = CheckCollector()
        # Every scenario here asks something csp answers, so every session gets this check. ran_csp() parses the
        # agent's shell commands; once PR 3's csp shim logs every invocation, it can read those records instead.
        checks.expect("ran csp", ran_csp(result), category="behavior")
        if scenario.checks is not None:
            scenario.checks(result, checks)
        record(results, run_id, result, checks)
    return result, access


# Not a stand-in: why the run's first forwarded call means every later call fails too, or None if it doesn't. A
# 4xx other than 429 says the key, its account (credits, model access) or the request is wrong. A failed connection
# says the network path is: DNS, a refused connection, or a certificate the proxy doesn't trust. Every call shares
# all of those. A 429, a 5xx, a dropped connection or a timeout can clear, so the run goes on and those sessions
# end as `error`. The proxy logs upstream_headers_ms only when the upstream answered.
def fails_for_good(call: dict[str, Any], upstream: Upstream) -> str | None:
    if "upstream_headers_ms" not in call:
        error = str(call.get("error", ""))
        if error.startswith("ClientConnector"):
            return f"the proxy couldn't connect to {upstream.name} ({error})"
        return None
    status = call["status"]
    return f"{upstream.name} refused its call with {status}" if 400 <= status < 500 and status != 429 else None


# Not a stand-in: what a certificate error means, given that the proxy trusts what the operating system trusts.
CERTIFICATE_HINT = (
    "The proxy checks the upstream's certificate against the operating system's trust store (the keychain, on "
    "macOS), so the operating system doesn't trust it either. On a corporate network that inspects TLS, the "
    "connection carries the network's own certificate, and the network's root certificate has to be installed "
    "and trusted on this machine. Ask whoever runs the network."
)


# Not a stand-in: one proxy log line, shortened for the terminal. The log file has every field.
def describe(line: dict[str, Any]) -> str:
    def tokens(usage: dict[str, int]) -> str:
        return f"{usage['input_tokens']} in / {usage['output_tokens']} out"

    event = line["event"]
    if event == "registered":
        return f"{event:<12} may call {', '.join(line['models'])}"
    if event == "revoked":
        return f"{event:<12} after {line['requests']} requests, {tokens(line['usage'])} tokens"
    call = " ".join(str(part) for part in (line["method"], line["route"], line.get("model")) if part)
    if event == "request":
        overhead = line["overhead_ms"]
        # status is null when the agent got none: the request was cancelled before the upstream answered.
        status = line["status"] if line["status"] is not None else f"no status ({line['error']})"
        return (
            f"{event:<12} {call} -> {status}, {tokens(line['usage'])} tokens, proxy overhead "
            f"{overhead['to_upstream']:.2f} ms out and {overhead.get('first_byte', 0):.2f} ms back"
        )
    return f"{event:<12} {call} -> {line['status']}: {line['reason']}"


# Not a stand-in: the walkthrough itself, which each PR extends. Represents a maintainer's run: run the tests
# (pytest, in the real suite), then read the proxy log, a transcript and the report (python -m csp_e2e.report).
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show how the e2e harness fits together.")
    parser.add_argument("--results", type=Path, help="Where to write session results (default: a new temp dir).")
    parser.add_argument(
        "--live",
        nargs="?",
        const="anthropic",
        choices=sorted(UPSTREAMS),
        help=f"Send the model calls to a real Messages API (default: anthropic), with the key from the file "
        f"{KEY_FILE_ENV} names. Costs a dozen or so short model calls.",
    )
    args = parser.parse_args(argv)
    results = args.results or Path(tempfile.mkdtemp(prefix="csp-e2e-walkthrough-"))
    run_id = f"walkthrough-{datetime.now():%Y%m%d-%H%M%S}"
    (results / run_id).mkdir(parents=True, exist_ok=True)
    log_path = results / run_id / "proxy.jsonl"

    with tempfile.TemporaryDirectory(prefix="csp-e2e-run-") as scratch:
        if not args.live:
            # The proxy reads the key only from this file. This overrides any CSP_E2E_LLM_PROVIDER_KEY_FILE you have
            # set, so a real key never goes to the stand-in API.
            key_file = Path(scratch) / "api.key"
            key_file.touch(mode=0o600)
            key_file.write_text(DUMMY_KEY)
            os.environ[KEY_FILE_ENV] = str(key_file)
        try:
            proxy = ProxyThread(log_path, live=args.live)
        except KeyFileError as exc:
            print(f"walkthrough: {exc}", file=sys.stderr)
            return 2

        with proxy:
            upstream = proxy.proxy.upstream
            print(f"CSP e2e harness walkthrough, as of PR 2 (the auth proxy){', live' if args.live else ''}")
            print(f"Checkout:  {repo_root()}")
            print(f"Results:   {results / run_id}")
            if proxy.api is None:
                print(f"Proxy:     {proxy.proxy.base_url}, in front of {upstream.name} at {upstream.base_url}")
                print(f"Key:       from {KEY_FILE_ENV}={os.environ[KEY_FILE_ENV]}")
            else:
                print(f"Proxy:     {proxy.proxy.base_url}, in front of a stand-in API at {proxy.api.base_url}")
            print(f"Proxy log: {log_path}")

            print("\n1. Sessions, one per outcome, and the calls and tokens the proxy counted for each\n")
            print(f"  {'scenario':<22} {'outcome':<20} {'calls':>5} {'tokens':<17} reason")
            accesses = {}
            checked = False
            for scenario in scenarios():
                result, access = run(scenario, Path(scratch), results, run_id, proxy)
                accesses[scenario.name] = access
                used = f"{access.usage.input_tokens} in / {access.usage.output_tokens} out"
                reason = result.failure_reason or ""
                print(f"  {scenario.name:<22} {result.outcome:<20} {access.requests:>5} {used:<17} {reason}")
                forwarded = [line for line in access.records if line["event"] == "request"]
                if forwarded and not checked:
                    checked = True
                    why = fails_for_good(forwarded[0], upstream)
                    if why is not None:
                        print(
                            f"\nwalkthrough: stopped after {scenario.name}, because {why}. Every other call uses the "
                            "same key, model, request and network path, so it would fail too. Fix that, then run "
                            "again.",
                            file=sys.stderr,
                        )
                        if forwarded[0].get("error") == "ClientConnectorCertificateError":
                            print(f"\n{CERTIFICATE_HINT}", file=sys.stderr)
                        return 1

            print("\n2. What status_check's agent was given, and what reached the API\n")
            first = accesses["status_check"]
            for name, value in proxy.agent_env(first).items():
                if value == first.bearer:
                    value = f"{value[:12]}...  (this session's bearer, revoked when it closed)"
                print(f"  {name}={value}")
            (call,) = [line for line in first.records if line["event"] == "request"]
            answered = "upstream_headers_ms" in call
            if answered:
                print(f"\n  The call went to {upstream.name} at {upstream.base_url}, which answered {call['status']}.")
            else:
                print(f"\n  The proxy got no answer from {upstream.name} at {upstream.base_url} ({call.get('error')}).")
            if proxy.api is not None and proxy.api.received:
                path, headers = proxy.api.received[0]
                print(f"  The stand-in API received POST {path}, with these credentials:")
                print(f"    x-api-key: {headers['x-api-key']}  (from {KEY_FILE_ENV}; the agent never had it)")
                print(f"    authorization: {headers.get('authorization', '(removed by the proxy)')}")
            elif proxy.api is None and answered and call["status"] == 200:
                # The real API doesn't echo what it received, so its status is the evidence.
                print(f"  The agent's bearer is no key, so {upstream.name} accepted the key from {KEY_FILE_ENV}.")
            if (tls := proxy.proxy.upstream_certificate) is not None:
                print(f"  TLS: the certificate for {tls['host']} was issued by {tls['issuer']}.")
                print(
                    "  If that isn't a public certificate authority, your network inspects this connection and can "
                    "read the key and every prompt."
                )

            print("\n3. craft_question's proxy log, ending with a call made with its bearer after it closed\n")
            late = accesses["craft_question"]
            try:
                call_model(proxy.agent_env(late), proxy.main_model, "Are you still there?", timeout=5.0)
                outcome = "a reply: the bearer was still live"
            except RuntimeError as refused:
                outcome = str(refused)
            for line in late.records:
                print(f"  {describe(line)}")
            print(f"\n  The late call got: {outcome}")

    print("\n4. The transcript of craft_question, with its checks, as written beside its JSON result\n")
    (transcript,) = (results / run_id).glob("session_*_craft_question_*.md")
    print("\n".join(f"  {line}" for line in transcript.read_text().splitlines()))

    print("\n5. The reliability report across every session of the run\n")
    print("\n".join(f"  {line}" for line in render(summarize(load_results(results, run_id)), run_id).splitlines()))
    print(f"\nRe-run the report: uv run --project tools/e2e python -m csp_e2e.report --dir {results} --run-id {run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
