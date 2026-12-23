"""The walkthrough example runs as documented and shows every outcome it says it shows."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import ssl
import subprocess
import sys
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from csp_e2e.results import load_results
from tests.fake_upstream import TLS_ISSUER, self_signed_tls

WALKTHROUGH = Path(__file__).resolve().parents[2] / "examples" / "walkthrough.py"


@pytest.fixture(scope="module")
def walkthrough(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, Path]:
    """The walkthrough's output and its run directory, from one run shared by the tests below."""
    results = tmp_path_factory.mktemp("results")
    done = subprocess.run(
        [sys.executable, str(WALKTHROUGH), "--results", str(results)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    (run,) = results.iterdir()
    return done.stdout, run


def test_the_walkthrough_shows_each_outcome_a_transcript_and_the_report(walkthrough: tuple[str, Path]) -> None:
    stdout, run = walkthrough
    outcomes: dict[str, list[str]] = {}
    for record in load_results(run.parent, run.name):
        outcomes.setdefault(record.test_name, []).append(record.outcome)
    assert {name: sorted(found) for name, found in outcomes.items()} == {
        "status_check": ["pass"],
        "craft_question": ["pass"],
        "forgot_csp": ["fail"],
        "unexpected_question": ["unscripted_question"],
        "endless_questions": ["max_turns_exceeded"],
        "stuck_agent": ["timeout"],
        "old_release": ["seed_unavailable"],
        "unpinned_model": ["error"],
        "list_crafts": ["fail", "fail", "pass"],
    }
    table = [line for line in stdout.splitlines() if " pass (" in line or " did not run" in line]
    rows = {line.split()[0]: line for line in table}
    assert "1/3 pass (33%)" in rows["list_crafts"] and rows["list_crafts"].endswith("** FLAKY **")
    assert stdout.count("** FLAKY **") == 1
    assert rows["forgot_csp"].endswith("** FAILING **")
    assert rows["old_release"].endswith("did not run  (1 seed unavailable)")
    assert "csp craft show retry-calls" in stdout
    # craft_question's transcript lists each of its checks; the warn is shown, and the session still passes.
    checks = [line.strip() for line in stdout.splitlines() if line.strip().startswith(("- pass:", "- warn:"))]
    assert checks == [
        "- pass: ran csp (behavior)",
        "- pass: showed retry-calls (behavior)",
        "- warn: answered in one turn (behavior)",
    ]
    assert "## Checks (2 pass, 1 warn)" in stdout and "> took 2 user turns to answer" in stdout


def test_the_walkthrough_shows_each_session_using_its_own_bearer_through_the_proxy(
    walkthrough: tuple[str, Path],
) -> None:
    stdout, run = walkthrough
    lines = [json.loads(line) for line in (run / "proxy.jsonl").read_text().splitlines()]
    events: dict[str, list[str]] = {}
    for line in lines:
        events.setdefault(line["session"], []).append(line["event"])

    # Every session is registered, makes one forwarded call per agent turn, and is revoked when it closes.
    # old_release never opens its host; unpinned_model's only call is refused.
    calls = {"craft_question": 2, "endless_questions": 3, "old_release": 0, "unpinned_model": 0}
    assert set(events) == {line["session"] for line in lines if line["event"] == "registered"}
    assert len(events) == 11
    for session, found in events.items():
        assert found[0] == "registered" and "revoked" in found, session
        assert found.count("request") == calls.get(session, 1), session
    assert events["unpinned_model"] == ["registered", "refused", "revoked"]
    (refused,) = [line for line in lines if line["event"] == "refused"]
    assert (refused["status"], refused["model"]) == (403, "claude-opus-4-1")
    # A call with craft_question's bearer after the session closed is refused and logged as after_close.
    assert events["craft_question"] == ["registered", "request", "request", "revoked", "after_close"]
    assert "The late call got: API error 401: csp-e2e proxy: session is closed" in stdout

    # The upstream got the key from the key file and no bearer, and neither appears in any log or result.
    (key,) = [line.split()[1] for line in stdout.splitlines() if line.strip().startswith("x-api-key:")]
    assert "authorization: (removed by the proxy)" in stdout
    assert "ANTHROPIC_BASE_URL=http://127.0.0.1:" in stdout
    for path in run.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert key not in text and "csp-e2e-" not in text, path.name


def test_the_live_walkthrough_needs_a_key_file_and_never_falls_back_to_the_dummy_key(tmp_path: Path) -> None:
    env = {name: value for name, value in os.environ.items() if name != "CSP_E2E_LLM_PROVIDER_KEY_FILE"}
    done = subprocess.run(
        [sys.executable, str(WALKTHROUGH), "--live", "--results", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )

    # The proxy reads the key before it listens, so nothing ran and nothing was sent anywhere.
    assert done.returncode == 2
    assert "CSP_E2E_LLM_PROVIDER_KEY_FILE is not set" in done.stderr
    assert done.stdout == ""
    assert [path.name for path in tmp_path.rglob("*") if path.is_file()] == []


def test_the_live_walkthrough_never_sends_a_key_to_the_other_service(tmp_path: Path) -> None:
    key_file = tmp_path / "anthropic.key"
    key_file.touch(mode=0o600)
    key_file.write_text("sk-ant-api03-not-a-real-key\n")
    results = tmp_path / "results"
    done = subprocess.run(
        [sys.executable, str(WALKTHROUGH), "--live", "openrouter", "--results", str(results)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "CSP_E2E_LLM_PROVIDER_KEY_FILE": str(key_file)},
    )

    # The proxy checks the key before it listens, so nothing ran and nothing was sent anywhere.
    assert done.returncode == 2
    assert "holds an Anthropic key, but the proxy forwards to OpenRouter" in done.stderr
    assert "sk-ant-api03" not in done.stderr + done.stdout
    assert [path.name for path in results.rglob("*") if path.is_file()] == []


def load_walkthrough(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The walkthrough as a module, so a test can swap its stand-in API's behavior and call main() in-process."""
    spec = importlib.util.spec_from_file_location("csp_e2e_walkthrough_example", WALKTHROUGH)
    assert spec is not None and spec.loader is not None
    walkthrough = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, walkthrough)  # @dataclass looks its module up there
    spec.loader.exec_module(walkthrough)
    # main() points the variable at its dummy key file; monkeypatch restores it after the test.
    monkeypatch.setenv("CSP_E2E_LLM_PROVIDER_KEY_FILE", "restored after the test")
    return walkthrough


def sessions_logged(results: Path) -> set[str]:
    (run,) = results.iterdir()
    return {json.loads(line)["session"] for line in (run / "proxy.jsonl").read_text().splitlines()}


@pytest.mark.parametrize(("status", "stops"), [(400, True), (401, True), (404, True), (429, False), (529, False)])
def test_the_walkthrough_stops_when_the_api_refuses_its_first_call_for_good(
    status: int, stops: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    walkthrough = load_walkthrough(monkeypatch)

    # The API's answer to an account with no credits, which a real --live run got. A 429 or 529 can clear.
    async def refuse(self: Any, request: web.Request) -> web.Response:
        await request.read()
        self.received.append((request.path_qs, request.headers.copy()))
        error = {"type": "invalid_request_error", "message": "Your credit balance is too low to access the API."}
        return web.json_response({"type": "error", "error": error}, status=status)

    monkeypatch.setattr(walkthrough.StandInApi, "_messages", refuse)
    code = walkthrough.main(["--results", str(tmp_path)])

    out, err = capsys.readouterr()
    if stops:
        assert code == 1
        assert f"stopped after status_check, because the stand-in API refused its call with {status}" in err
        assert f"API error {status}: Your credit balance is too low" in out
        assert sessions_logged(tmp_path) == {"status_check"}
    else:
        assert code == 0 and "stopped" not in err
        assert f"which answered {status}." in out
        assert len(sessions_logged(tmp_path)) == 11


def test_the_walkthrough_stops_when_the_proxy_cannot_connect_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    walkthrough = load_walkthrough(monkeypatch)

    # Nothing listens on the port, as when DNS, a firewall or an untrusted certificate stops the connection.
    async def start_nowhere(self: Any) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"

    monkeypatch.setattr(walkthrough.StandInApi, "start", start_nowhere)
    code = walkthrough.main(["--results", str(tmp_path)])

    out, err = capsys.readouterr()
    assert code == 1
    assert "stopped after status_check, because the proxy couldn't connect to the stand-in API" in err
    assert "(ClientConnectorError)" in err
    assert "inspects TLS" not in err  # the certificate hint is only for certificate errors
    assert "upstream request failed (ClientConnectorError)" in out
    assert sessions_logged(tmp_path) == {"status_check"}


def test_the_walkthrough_says_when_the_upstream_never_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    walkthrough = load_walkthrough(monkeypatch)

    # The upstream takes the request and hangs up without answering. That can clear, so the run goes on.
    async def hang_up(self: Any, request: web.Request) -> web.Response:
        await request.read()
        self.received.append((request.path_qs, request.headers.copy()))
        assert request.transport is not None
        request.transport.close()
        return web.Response()

    monkeypatch.setattr(walkthrough.StandInApi, "_messages", hang_up)
    code = walkthrough.main(["--results", str(tmp_path)])

    out, err = capsys.readouterr()
    assert code == 0 and "stopped" not in err
    assert "The proxy got no answer from the stand-in API at http://127.0.0.1:" in out
    assert "(ServerDisconnectedError)" in out
    assert "which answered 502" not in out
    assert len(sessions_logged(tmp_path)) == 11


def test_a_reply_cut_off_mid_stream_ends_its_session_as_error_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    walkthrough = load_walkthrough(monkeypatch)

    # The upstream starts a stream and drops the connection, as when the API or the network cuts a reply short.
    async def cut_off(self: Any, request: web.Request) -> web.StreamResponse:
        await request.read()
        self.received.append((request.path_qs, request.headers.copy()))
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'event: ping\ndata: {"type": "ping"}\n\n')
        assert request.transport is not None
        request.transport.close()
        return response

    monkeypatch.setattr(walkthrough.StandInApi, "_messages", cut_off)
    code = walkthrough.main(["--results", str(tmp_path)])

    _, err = capsys.readouterr()
    assert code == 0 and "stopped" not in err
    (run,) = tmp_path.iterdir()
    (status_check,) = [r for r in load_results(tmp_path, run.name) if r.test_name == "status_check"]
    assert status_check.outcome == "error"
    assert "cut off or malformed: IncompleteRead" in (status_check.failure_reason or "")
    assert len(sessions_logged(tmp_path)) == 11


def test_a_request_line_with_no_status_is_described_by_its_error(monkeypatch: pytest.MonkeyPatch) -> None:
    walkthrough = load_walkthrough(monkeypatch)
    # What the proxy logs for a request cancelled before the upstream answered.
    line = {
        "event": "request",
        "method": "POST",
        "route": "/v1/messages",
        "model": "claude-sonnet-5-6",
        "overhead_ms": {"to_upstream": 0.1},
        "status": None,
        "error": "session_revoked",
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }

    assert "-> no status (session_revoked), 0 in / 0 out tokens" in walkthrough.describe(line)


def https_stand_in(server_tls: ssl.SSLContext) -> Any:
    """A StandInApi.start that serves HTTPS with the given certificate."""

    async def start(self: Any) -> None:
        app = web.Application()
        app.router.add_post("/v1/messages", self._messages)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=server_tls).start()
        host, port = self._runner.addresses[0][:2]
        self.base_url = f"https://{host}:{port}"

    return start


def test_a_certificate_error_stops_the_walkthrough_with_the_tls_inspection_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A self-signed certificate fails the proxy's check the way an untrusted TLS-inspecting network's does.
    server_tls, _ = self_signed_tls(tmp_path)
    walkthrough = load_walkthrough(monkeypatch)
    monkeypatch.setattr(walkthrough.StandInApi, "start", https_stand_in(server_tls))
    results = tmp_path / "results"
    code = walkthrough.main(["--results", str(results)])

    out, err = capsys.readouterr()
    assert code == 1
    assert "because the proxy couldn't connect to the stand-in API (ClientConnectorCertificateError)" in err
    assert "operating system's trust store" in err and "network that inspects TLS" in err
    assert sessions_logged(results) == {"status_check"}


def test_the_walkthrough_shows_who_issued_the_upstreams_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # An HTTPS stand-in whose certificate the proxy is told to trust, as the OS trusts an inspecting network's.
    server_tls, cert = self_signed_tls(tmp_path)
    trusting = ssl.create_default_context(cafile=cert)
    trusting.check_hostname = False  # the test certificate names no IP address; this test is about the issuer
    walkthrough = load_walkthrough(monkeypatch)
    monkeypatch.setattr(walkthrough.StandInApi, "start", https_stand_in(server_tls))
    monkeypatch.setattr(walkthrough, "AuthProxy", partial(walkthrough.AuthProxy, tls=trusting))
    code = walkthrough.main(["--results", str(tmp_path / "results")])

    out, err = capsys.readouterr()
    assert code == 0, err
    assert f"TLS: the certificate for 127.0.0.1 was issued by {TLS_ISSUER} / 127.0.0.1." in out
    assert "your network inspects this connection" in out
