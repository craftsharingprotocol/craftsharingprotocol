"""The auth proxy against a fake upstream: bearers, routes, headers, key file, models, streaming, usage, logs."""

from __future__ import annotations

import asyncio
import gzip
import hmac
import json
import socket
import ssl
import time
from pathlib import Path
from statistics import median
from typing import Any

import aiohttp
import pytest
import truststore
from aiohttp import web

from csp_e2e import proxy as proxy_module
from csp_e2e.proxy import (
    ANTHROPIC,
    KEY_FILE_ENV,
    OPENROUTER,
    UPSTREAM_TIMEOUT,
    AuthProxy,
    KeyFileError,
    SseUsage,
    Upstream,
    Usage,
)
from tests.fake_upstream import (
    CUT,
    MESSAGE_USAGE,
    MODEL,
    REPLY_TEXT,
    STREAM_USAGE,
    TLS_ISSUER,
    FakeUpstream,
    default_script,
    self_signed_tls,
    sse,
)

REAL_KEY = "upstream-key-held-only-by-the-proxy"
ALIASES = {"sonnet": MODEL, "haiku": "claude-haiku-5-5", "opus": "claude-opus-5-5"}
MAIN_MODEL = "claude-opus-5-6"


@pytest.fixture
def key_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "anthropic.key"
    path.write_text(REAL_KEY + "\n")
    path.chmod(0o600)
    monkeypatch.setenv(KEY_FILE_ENV, str(path))
    return path


@pytest.fixture
async def upstream():
    async with FakeUpstream() as fake:
        yield fake


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "proxy.jsonl"


@pytest.fixture
async def proxy(key_file: Path, upstream: FakeUpstream, log_path: Path):
    async with AuthProxy(upstream=upstream.base_url, log_path=log_path) as running:
        yield running


@pytest.fixture
async def client():
    async with aiohttp.ClientSession() as session:
        yield session


def auth(session: proxy_module.ProxySession) -> dict[str, str]:
    return {"authorization": f"Bearer {session.bearer}"}


def message(model: str = MAIN_MODEL, *, stream: bool = True, text: str = "hello") -> dict[str, object]:
    return {"model": model, "max_tokens": 64, "stream": stream, "messages": [{"role": "user", "content": text}]}


def log_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def requests_logged(session: proxy_module.ProxySession) -> list[dict[str, object]]:
    return [r for r in session.records if r["event"] == "request"]


# Bearers and sessions


@pytest.mark.parametrize("carrier", ["authorization", "x-api-key"])
async def test_a_registered_bearer_is_forwarded(proxy, upstream, client, carrier):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    headers = auth(session) if carrier == "authorization" else {"x-api-key": session.bearer}

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=headers) as resp:
        assert resp.status == 200
        await resp.read()

    assert len(upstream.received) == 1
    assert session.requests == 1


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Bearer csp-e2e-not-a-registered-bearer"}, {"authorization": "Basic dXNlcjpwYXNz"}],
    ids=["missing", "unknown", "not-bearer"],
)
async def test_an_unknown_or_missing_bearer_is_refused(proxy, upstream, client, log_path, headers):
    proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=headers) as resp:
        assert resp.status == 401
        assert (await resp.json())["error"]["type"] == "authentication_error"

    assert upstream.received == []
    assert log_lines(log_path)[-1]["event"] == "unauthenticated"


async def test_a_revoked_bearer_is_refused_and_logged_after_close(proxy, upstream, client, log_path):
    closed = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name="closed")
    still_open = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name="open")
    proxy.revoke(closed)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(closed)) as resp:
        assert resp.status == 401
    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(still_open)) as resp:
        assert resp.status == 200
        await resp.read()

    assert len(upstream.received) == 1
    after_close = [r for r in closed.records if r["event"] == "after_close"]
    assert after_close == [
        {
            "ts": after_close[0]["ts"],
            "session": "closed",
            "event": "after_close",
            "method": "POST",
            "route": "/v1/messages",
            "status": 401,
            "reason": "session is closed",
        }
    ]
    assert after_close[0] in log_lines(log_path)


async def test_bearers_are_compared_in_constant_time_against_every_session(proxy, client, monkeypatch):
    sessions = [proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES) for _ in range(3)]
    compared: list[bytes] = []
    real_compare = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        compared.append(b)
        return real_compare(a, b)

    monkeypatch.setattr(proxy_module.hmac, "compare_digest", spy)
    async with client.get(f"{proxy.base_url}/v1/models", headers=auth(sessions[0])) as resp:
        assert resp.status == 200

    assert compared == [s.bearer.encode() for s in sessions]


async def test_each_session_gets_its_own_bearer_kept_out_of_its_repr(proxy):
    first = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    second = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    assert first.bearer != second.bearer
    assert first.bearer not in repr(first)
    with pytest.raises(ValueError, match="already exists"):
        proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name=first.name)


# Routes


@pytest.mark.parametrize(
    ("method", "target", "body"),
    [
        ("POST", "/v1/messages?beta=true", message()),
        ("POST", "/v1/messages/count_tokens?beta=true", message(stream=False)),
        ("GET", "/v1/models?limit=1000", None),
    ],
)
async def test_allowed_routes_pass_their_query_string_through(proxy, upstream, client, method, target, body):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.request(method, proxy.base_url + target, json=body, headers=auth(session)) as resp:
        assert resp.status == 200
        await resp.read()

    path, _, query = target.partition("?")
    assert [(r.method, r.path, r.query) for r in upstream.received] == [(method, path, query)]


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/v1/messages", 405),
        ("DELETE", "/v1/models", 405),
        ("POST", "/v1/complete", 404),
        ("POST", "/v1/messages/batches", 404),
        ("POST", "/v1/messages/", 404),
        ("POST", "/v1//messages", 404),
        ("GET", "/v1/models/claude-opus-5-6", 404),
        ("POST", "/v1/files", 404),
    ],
)
async def test_other_routes_are_refused(proxy, upstream, client, log_path, method, path, status):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.request(method, proxy.base_url + path, json=message(), headers=auth(session)) as resp:
        assert resp.status == status

    assert upstream.received == []
    assert log_lines(log_path)[-1] | {"ts": None} == {
        "ts": None,
        "session": session.name,
        "event": "refused",
        "method": method,
        "route": path,
        "status": status,
        "reason": f"{method} {path} is not allowed",
    }


# Headers


async def test_agent_credentials_are_stripped_and_the_real_key_injected(proxy, upstream, client):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    headers = {
        **auth(session),
        "x-api-key": "agent-supplied-key",
        "cookie": "sid=agent-cookie",
        "proxy-authorization": "Basic YWdlbnQ6cHJveHk=",
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "claude-code-20250219,interleaved-thinking-2025-05-14",
        "x-app": "cli",
    }

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=headers) as resp:
        assert resp.status == 200
        await resp.read()

    sent = upstream.received[0].headers
    assert "authorization" not in sent
    assert "cookie" not in sent
    assert "proxy-authorization" not in sent
    assert sent.getall("x-api-key") == [REAL_KEY]
    assert sent["anthropic-version"] == "2023-06-01"
    assert sent["anthropic-beta"] == "claude-code-20250219,interleaved-thinking-2025-05-14"
    assert sent["x-app"] == "cli"


async def test_a_bearer_upstream_gets_the_real_key_as_its_only_authorization(key_file, upstream, client):
    # OpenRouter takes the key this way. The agent's bearer travels in the same header, and must not survive.
    bearer_upstream = Upstream("fake OpenRouter", upstream.base_url, "bearer")
    async with AuthProxy(upstream=bearer_upstream) as running:
        session = running.register(main_model=MAIN_MODEL, alias_map=ALIASES)
        headers = {**auth(session), "x-api-key": "agent-supplied-key", "anthropic-version": "2023-06-01"}
        async with client.post(f"{running.base_url}/v1/messages", json=message(), headers=headers) as resp:
            assert resp.status == 200
            await resp.read()

    sent = upstream.received[0].headers
    assert sent.getall("authorization") == [f"Bearer {REAL_KEY}"]
    assert "x-api-key" not in sent
    assert session.bearer not in str(list(sent.items()))
    assert sent["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize(
    ("service", "key", "other"),
    [(ANTHROPIC, "sk-or-v1-0123456789", "OpenRouter"), (OPENROUTER, "sk-ant-api03-0123456789", "Anthropic")],
)
async def test_the_other_services_key_stops_the_proxy_starting(key_file, service, key, other):
    key_file.write_text(key + "\n")

    with pytest.raises(KeyFileError) as raised:
        await AuthProxy(upstream=service).start()

    message = str(raised.value)
    assert f"holds an {other} key, but the proxy forwards to {service.name}" in message
    assert key not in message


@pytest.mark.parametrize(
    ("service", "key"),
    [(ANTHROPIC, "sk-ant-api03-0123456789"), (OPENROUTER, "sk-or-v1-0123456789"), (OPENROUTER, REAL_KEY)],
)
async def test_a_key_for_the_same_service_or_an_unknown_one_is_accepted(key_file, service, key):
    key_file.write_text(key + "\n")
    # Starting binds 127.0.0.1 only; nothing reaches the service until a request comes in.
    async with AuthProxy(upstream=service) as running:
        assert running.base_url.startswith("http://127.0.0.1:")


async def test_a_compressed_request_body_is_forwarded_decoded(proxy, upstream, client):
    # aiohttp's server decodes the body, so the upstream must not be told it is still gzip.
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    body = json.dumps(message()).encode()
    headers = {**auth(session), "content-type": "application/json", "content-encoding": "gzip"}

    async with client.post(f"{proxy.base_url}/v1/messages", data=gzip.compress(body), headers=headers) as resp:
        assert resp.status == 200
        await resp.read()

    assert "content-encoding" not in upstream.received[0].headers
    assert upstream.received[0].body == body


async def test_upstream_redirects_go_back_to_the_agent_without_the_key(proxy, upstream, client):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    async with FakeUpstream() as elsewhere:

        async def redirect(_request: web.Request) -> web.StreamResponse:
            raise web.HTTPTemporaryRedirect(f"{elsewhere.base_url}/v1/messages")

        upstream.respond = redirect
        async with client.post(
            f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session), allow_redirects=False
        ) as resp:
            assert resp.status == 307
            assert resp.headers["location"] == f"{elsewhere.base_url}/v1/messages"

        assert elsewhere.received == []


# Key file


async def test_the_key_is_never_taken_from_the_environment(monkeypatch):
    monkeypatch.delenv(KEY_FILE_ENV, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", REAL_KEY)

    with pytest.raises(KeyFileError, match=f"{KEY_FILE_ENV} is not set"):
        await AuthProxy().start()


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (lambda p: p.chmod(0o644), "has mode 0644; run: chmod 600"),
        (lambda p: p.chmod(0o640), "has mode 0640; run: chmod 600"),
        (lambda p: p.write_text("  \n"), "is empty"),
        (lambda p: p.unlink(), "No such file or directory"),
        (lambda p: (p.unlink(), p.mkdir()), "is not a regular file"),
    ],
    ids=["world-readable", "group-readable", "empty", "missing", "directory"],
)
async def test_an_unsafe_or_unusable_key_file_stops_the_proxy_starting(key_file, setup, message):
    setup(key_file)

    with pytest.raises(KeyFileError, match=message) as raised:
        await AuthProxy().start()
    assert REAL_KEY not in str(raised.value)


async def test_a_read_only_key_file_is_accepted(key_file, upstream):
    key_file.chmod(0o400)

    async with AuthProxy(upstream=upstream.base_url) as running:
        assert running.base_url.startswith("http://127.0.0.1:")


# Models


@pytest.mark.parametrize("model", [MAIN_MODEL, *ALIASES.values()])
@pytest.mark.parametrize("route", ["/v1/messages", "/v1/messages/count_tokens"])
async def test_the_main_model_and_the_alias_map_models_are_allowed(proxy, client, route, model):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(proxy.base_url + route, json=message(model), headers=auth(session)) as resp:
        assert resp.status == 200
        await resp.read()


@pytest.mark.parametrize("route", ["/v1/messages", "/v1/messages/count_tokens"])
async def test_any_other_model_is_refused(proxy, upstream, client, log_path, route):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(proxy.base_url + route, json=message("claude-other-9"), headers=auth(session)) as resp:
        assert resp.status == 403
        assert (await resp.json())["error"]["type"] == "permission_error"

    assert upstream.received == []
    assert log_lines(log_path)[-1]["model"] == "claude-other-9"


@pytest.mark.parametrize(
    "fallbacks",
    ["default", [{"model": "claude-other-9"}], [{"model": MODEL}, {"model": "claude-other-9"}], [{}], {"model": MODEL}],
    ids=["default", "other-model", "one-of-two", "no-model", "not-a-list"],
)
async def test_server_side_fallbacks_to_any_other_model_are_refused(proxy, upstream, client, log_path, fallbacks):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    body = {**message(), "fallbacks": fallbacks}

    async with client.post(f"{proxy.base_url}/v1/messages", json=body, headers=auth(session)) as resp:
        assert resp.status == 403
        assert (await resp.json())["error"]["type"] == "permission_error"

    assert upstream.received == []
    assert log_lines(log_path)[-1]["event"] == "refused"


async def test_server_side_fallbacks_to_allowed_models_are_forwarded(proxy, upstream, client):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    fallbacks = [{"model": model} for model in ALIASES.values()]

    async with client.post(
        f"{proxy.base_url}/v1/messages", json={**message(), "fallbacks": fallbacks}, headers=auth(session)
    ) as resp:
        assert resp.status == 200
        await resp.read()

    assert json.loads(upstream.received[0].body)["fallbacks"] == fallbacks


@pytest.mark.parametrize(
    "body", [b"not json", b"[1, 2]", b'{"messages": []}', b'{"model": 7}'], ids=["text", "array", "no-model", "number"]
)
async def test_a_body_without_a_model_is_refused(proxy, upstream, client, body):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", data=body, headers=auth(session)) as resp:
        assert resp.status == 400

    assert upstream.received == []


# Streaming


async def test_sse_is_forwarded_chunk_by_chunk(proxy, upstream, client):
    first, *rest = default_script()
    gate = asyncio.Event()
    upstream.script = [first, gate, *rest]
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
        assert resp.headers["content-type"] == "text/event-stream"
        # The upstream is holding the rest of the stream until the gate opens, so the first event can only
        # arrive here if the proxy forwarded it on its own.
        try:
            early = await asyncio.wait_for(resp.content.readexactly(len(first)), timeout=5)
        finally:
            gate.set()
        assert early == first
        assert await resp.content.read() == b"".join(rest)


def test_upstream_streams_have_no_idle_timeout():
    assert UPSTREAM_TIMEOUT.total is None
    assert UPSTREAM_TIMEOUT.sock_read is None


async def test_one_keep_alive_upstream_connection_serves_every_session(proxy, upstream, client):
    sessions = [proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES) for _ in range(2)]

    for session in sessions * 2:
        async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
            await resp.read()
        async with client.get(f"{proxy.base_url}/v1/models", headers=auth(session)) as resp:
            await resp.read()

    assert len(upstream.received) == 8
    assert len({r.peer for r in upstream.received}) == 1


async def test_a_cookie_the_upstream_sets_never_reaches_another_session(key_file, upstream, client):
    async def set_cookie(request: web.Request) -> web.Response:
        response = web.json_response({"type": "message", "usage": MESSAGE_USAGE})
        response.set_cookie("__cf_bm", "set-for-the-first-session")
        return response

    upstream.respond = set_cookie
    # aiohttp's cookie jar ignores IP addresses, so name the upstream by host name, as a real one is.
    async with AuthProxy(upstream=upstream.base_url.replace("127.0.0.1", "localhost")) as running:
        for _ in range(2):
            session = running.register(main_model=MAIN_MODEL, alias_map=ALIASES)
            async with client.post(
                f"{running.base_url}/v1/messages", json=message(stream=False), headers=auth(session)
            ) as resp:
                assert resp.status == 200
                await resp.read()

    assert [r.headers.get("cookie") for r in upstream.received] == [None, None]


async def test_an_upstream_cut_mid_stream_reaches_the_agent_as_an_error(proxy, upstream, client):
    first, *_ = default_script()
    upstream.script = [first, CUT]
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
        assert resp.status == 200
        with pytest.raises(aiohttp.ClientPayloadError):
            await resp.read()

    assert requests_logged(session)[0]["error"] == "ClientPayloadError"


async def test_an_unreachable_upstream_is_a_502(key_file, client, log_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    async with AuthProxy(upstream=f"http://127.0.0.1:{closed_port}", log_path=log_path) as running:
        session = running.register(main_model=MAIN_MODEL, alias_map=ALIASES)
        async with client.post(f"{running.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
            assert resp.status == 502
            assert (await resp.json())["error"]["type"] == "api_error"

    assert requests_logged(session)[0]["error"] == "ClientConnectorError"


# Upstream TLS


def test_the_default_tls_context_is_the_operating_systems_and_checks_chain_and_hostname():
    context = proxy_module.system_tls()
    assert isinstance(context, truststore.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


async def test_an_upstream_certificate_the_operating_system_does_not_trust_is_refused(
    key_file, client, log_path, tmp_path
):
    server_tls, _ = self_signed_tls(tmp_path)
    async with FakeUpstream(tls=server_tls) as untrusted, AuthProxy(upstream=untrusted.base_url) as running:
        session = running.register(main_model=MAIN_MODEL, alias_map=ALIASES)
        async with client.post(f"{running.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
            assert resp.status == 502

    # The handshake failed, so the request, and the key in its headers, never went out.
    assert untrusted.received == []
    assert requests_logged(session)[0]["error"] == "ClientConnectorCertificateError"
    assert running.upstream_certificate is None


async def test_the_upstream_certificates_issuer_is_recorded_and_logged_once(key_file, client, log_path, tmp_path):
    server_tls, cert = self_signed_tls(tmp_path)
    trusting = ssl.create_default_context(cafile=cert)
    trusting.check_hostname = False  # the test certificate names no IP address; this test is about the issuer
    async with (
        FakeUpstream(tls=server_tls) as upstream,
        AuthProxy(upstream=upstream.base_url, log_path=log_path, tls=trusting) as running,
    ):
        session = running.register(main_model=MAIN_MODEL, alias_map=ALIASES)
        # The first reply is plain JSON, which can arrive whole before the proxy looks at it. aiohttp then gives
        # the connection back to its pool at once, and the certificate must still be found.
        for stream in (False, True):
            body = message(stream=stream)
            async with client.post(f"{running.base_url}/v1/messages", json=body, headers=auth(session)) as resp:
                assert resp.status == 200
                await resp.read()

    expected = {"host": "127.0.0.1", "issuer": f"{TLS_ISSUER} / 127.0.0.1", "subject": "127.0.0.1"}
    assert running.upstream_certificate == expected
    logged = [line for line in log_lines(log_path) if line["event"] == "upstream_tls"]
    assert [{k: line[k] for k in expected} for line in logged] == [expected]
    assert REAL_KEY not in log_path.read_text() and session.bearer not in log_path.read_text()


async def test_a_plain_http_upstream_records_no_certificate(proxy, client, log_path):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
        await resp.read()

    assert proxy.upstream_certificate is None
    assert all(line["event"] != "upstream_tls" for line in log_lines(log_path))


# Request lifecycle


@pytest.mark.parametrize("phase", ["headers", "stream", "json"])
@pytest.mark.parametrize("ending", ["disconnect", "revoke"])
async def test_ending_a_request_closes_its_stalled_upstream(proxy, upstream, client, phase, ending):
    entered, received, stopped, gate = (asyncio.Event() for _ in range(4))
    first = default_script()[0] if phase == "stream" else b'{"id":"msg_fake",'

    async def stall(request: web.Request) -> web.StreamResponse:
        try:
            response = web.StreamResponse(
                headers={"content-type": "text/event-stream" if phase == "stream" else "application/json"}
            )
            if phase != "headers":
                await response.prepare(request)
                await response.write(first)
            entered.set()
            await gate.wait()
            return response
        finally:
            stopped.set()

    upstream.respond = stall
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async def consume() -> None:
        async with client.post(
            f"{proxy.base_url}/v1/messages", json=message(stream=phase == "stream"), headers=auth(session)
        ) as response:
            if phase != "headers":
                await response.content.readexactly(len(first))
                received.set()
            await response.read()

    pending = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        if phase != "headers":
            await asyncio.wait_for(received.wait(), timeout=5)
        if ending == "disconnect":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            proxy.revoke(session)
            proxy.revoke(session)  # Revocation stays idempotent while cleanup is pending.
            with pytest.raises(aiohttp.ClientError):
                await asyncio.wait_for(pending, timeout=5)

        # No more upstream bytes are sent: cancellation must close even an idle connection.
        await asyncio.wait_for(stopped.wait(), timeout=5)
        (record,) = requests_logged(session)
        assert record["error"] == ("agent_disconnected" if ending == "disconnect" else "session_revoked")
        # Cancelled before the status line arrived, the agent got no status, and the line says so.
        assert record["status"] == (None if phase == "headers" else 200)
        assert record["usage"] == (
            {**STREAM_USAGE, "output_tokens": 1} if phase == "stream" else dict.fromkeys(STREAM_USAGE, 0)
        )
        if ending == "disconnect":
            proxy.revoke(session)
        assert [r["event"] for r in session.records] == ["registered", "request", "revoked"]
        assert session.records[-1]["usage"] == record["usage"]
        assert session.records[-1]["requests"] == 1
    finally:
        gate.set()
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def test_revocation_cancels_only_its_session_and_logs_totals_after_all_forwards(
    proxy, upstream, client, log_path
):
    first, *rest = default_script()
    gate = asyncio.Event()
    ready: asyncio.Queue[None] = asyncio.Queue()

    async def stall(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"content-type": "text/event-stream"})
        await response.prepare(request)
        await response.write(first)
        await gate.wait()
        for chunk in rest:
            await response.write(chunk)
        return response

    upstream.respond = stall
    closed = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name="closed")
    survivor = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name="survivor")

    async def consume(session: proxy_module.ProxySession) -> None:
        async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as response:
            await response.content.readexactly(len(first))
            ready.put_nowait(None)
            await response.read()

    cancelled = [asyncio.create_task(consume(closed)) for _ in range(2)]
    surviving = asyncio.create_task(consume(survivor))
    try:
        for _ in range(3):
            await asyncio.wait_for(ready.get(), timeout=5)
        proxy.revoke(closed)
        assert closed.revoked
        assert not any(r["event"] == "revoked" for r in closed.records)
        for pending in cancelled:
            with pytest.raises(aiohttp.ClientPayloadError):
                await asyncio.wait_for(pending, timeout=5)
        assert not surviving.done()
        assert [r["event"] for r in closed.records] == ["registered", "request", "request", "revoked"]
        assert all(r["error"] == "session_revoked" for r in requests_logged(closed))
        assert closed.records[-1]["requests"] == 2
        assert closed.records[-1]["usage"] == {k: 2 * v for k, v in {**STREAM_USAGE, "output_tokens": 1}.items()}
        assert closed.records[-1]["usage"] == vars(closed.usage)
        assert closed.records[-1] == [r for r in log_lines(log_path) if r["session"] == "closed"][-1]

        proxy.revoke(closed)
        async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(closed)) as response:
            assert response.status == 401
        assert len(upstream.received) == 3
        assert sum(r["event"] == "revoked" for r in closed.records) == 1
        gate.set()
        await asyncio.wait_for(surviving, timeout=5)
        assert survivor.usage == Usage(**STREAM_USAGE)
    finally:
        gate.set()
        for pending in [*cancelled, surviving]:
            pending.cancel()
        await asyncio.gather(*cancelled, surviving, return_exceptions=True)


# Usage


def test_sse_usage_survives_any_chunking_and_crlf_line_endings():
    stream = b"".join(default_script()).replace(b"\n", b"\r\n")
    stream += b": keep-alive comment\r\n\r\ndata: not json\r\n\r\n"
    parser = SseUsage()

    for i in range(len(stream)):
        parser.feed(stream[i : i + 1])

    assert parser.usage == Usage(**STREAM_USAGE)
    assert parser.model == MODEL


# The fake upstream always answers as MODEL, so a session that asks for MAIN_MODEL shows the reply's model is logged,
# not the request's.
@pytest.mark.parametrize("stream", [True, False], ids=["sse", "json"])
async def test_the_model_that_answered_is_logged(proxy, client, stream):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(stream=stream), headers=auth(session)) as resp:
        await resp.read()

    (record,) = requests_logged(session)
    assert (record["model"], record["answered_model"]) == (MAIN_MODEL, MODEL)


async def test_a_server_side_fallback_mid_stream_logs_the_model_that_took_over(proxy, upstream, client):
    first, *rest = default_script()
    handover = {
        "type": "content_block_start",
        "index": 1,
        "content_block": {
            "type": "fallback",
            "from": {"model": MODEL},
            "to": {"model": "claude-haiku-5-5"},
            "trigger": {"type": "refusal", "category": "cyber"},
        },
    }
    upstream.script = [first, sse("content_block_start", handover), *rest]
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(), headers=auth(session)) as resp:
        await resp.read()

    assert requests_logged(session)[0]["answered_model"] == "claude-haiku-5-5"


async def test_a_reply_that_names_no_model_logs_null(proxy, upstream, client):
    async def refuse(request: web.Request) -> web.Response:
        return web.json_response({"type": "error", "error": {"type": "overloaded_error"}}, status=529)

    upstream.respond = refuse
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    async with client.post(f"{proxy.base_url}/v1/messages", json=message(stream=False), headers=auth(session)) as resp:
        assert resp.status == 529

    assert requests_logged(session)[0]["answered_model"] is None


async def test_usage_is_counted_per_session(proxy, client):
    first = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    second = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)

    for session, body in [(first, message()), (first, message(stream=False)), (second, message())]:
        async with client.post(f"{proxy.base_url}/v1/messages", json=body, headers=auth(session)) as resp:
            await resp.read()
    for session in (first, second):
        async with client.post(
            f"{proxy.base_url}/v1/messages/count_tokens", json=message(stream=False), headers=auth(session)
        ) as resp:
            await resp.read()

    assert first.usage == Usage(**{k: STREAM_USAGE[k] + MESSAGE_USAGE[k] for k in STREAM_USAGE})
    assert second.usage == Usage(**STREAM_USAGE)
    assert [r.get("usage") for r in requests_logged(first)] == [STREAM_USAGE, MESSAGE_USAGE, None]


# Logging


async def test_log_lines_hold_metadata_never_bodies_bearers_or_keys(proxy, client, log_path):
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES, name="scenario-1")
    prompt = "a prompt the log must not hold"

    async with client.post(
        f"{proxy.base_url}/v1/messages?beta=true", json=message(MODEL, text=prompt), headers=auth(session)
    ) as resp:
        assert REPLY_TEXT in (await resp.text())
    proxy.revoke(session)

    lines = log_lines(log_path)
    assert [line["event"] for line in lines] == ["registered", "request", "revoked"]
    request = lines[1]
    assert request["session"] == "scenario-1"
    assert (request["method"], request["route"], request["model"]) == ("POST", "/v1/messages", MODEL)
    assert (request["status"], request["stream"], request["usage"]) == (200, True, STREAM_USAGE)
    assert set(request["overhead_ms"]) == {"to_upstream", "first_byte"}
    assert request["total_ms"] >= request["upstream_headers_ms"] > 0
    assert lines[2] | {"ts": None} == {
        "ts": None,
        "session": "scenario-1",
        "event": "revoked",
        "requests": 1,
        "usage": STREAM_USAGE,
    }
    text = log_path.read_text()
    for secret in (REAL_KEY, session.bearer, prompt, REPLY_TEXT):
        assert secret not in text


# Overhead

OVERHEAD_BOUND_MS = 25.0
OVERHEAD_ROUNDS = 20


async def timed_call(client: aiohttp.ClientSession, url: str, headers: dict[str, str], body: bytes):
    """Milliseconds to the first body byte, and to the end of the body."""
    started = time.perf_counter()
    first = None
    async with client.post(url, data=body, headers=headers) as resp:
        assert resp.status == 200
        async for _ in resp.content.iter_any():
            first = first or time.perf_counter()
    ended = time.perf_counter()
    assert first is not None
    return (first - started) * 1000, (ended - started) * 1000


async def test_the_proxy_adds_little_to_time_to_first_byte_or_total_time(proxy, upstream, client):
    # Events 5 ms apart, so each arrives as its own chunk and a proxy that buffered the stream would add about
    # 35 ms to the first byte, over the bound. The request is the size of a long conversation.
    upstream.script = [step for event in default_script() for step in (0.005, event)]
    body = json.dumps(message(MODEL, text="x" * 256 * 1024)).encode()
    session = proxy.register(main_model=MAIN_MODEL, alias_map=ALIASES)
    content_type = {"content-type": "application/json"}
    direct = (f"{upstream.base_url}/v1/messages", {"x-api-key": "direct", **content_type})
    proxied = (f"{proxy.base_url}/v1/messages", {**auth(session), **content_type})

    for url, headers in (direct, proxied):  # open the keep-alive connections before timing
        await timed_call(client, url, headers, body)
    samples: dict[str, list[tuple[float, float]]] = {"direct": [], "proxied": []}
    for _ in range(OVERHEAD_ROUNDS):  # alternate, so drift on the machine affects both sides alike
        samples["direct"].append(await timed_call(client, *direct, body))
        samples["proxied"].append(await timed_call(client, *proxied, body))

    added_first_byte = median(s[0] for s in samples["proxied"]) - median(s[0] for s in samples["direct"])
    added_total = median(s[1] for s in samples["proxied"]) - median(s[1] for s in samples["direct"])
    print(f"proxy overhead, medians: first byte +{added_first_byte:.2f} ms, total +{added_total:.2f} ms")
    assert added_first_byte < OVERHEAD_BOUND_MS
    assert added_total < OVERHEAD_BOUND_MS
