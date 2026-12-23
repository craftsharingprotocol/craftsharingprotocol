"""Localhost auth proxy: agent sessions reach the Messages API with a per-session bearer, never the real key.

The proxy runs as an asyncio HTTP server inside the harness process, bound to 127.0.0.1 on a random port.
Each session is registered for a random bearer, which the agent sends as its ``ANTHROPIC_AUTH_TOKEN``;
the proxy swaps it for the real key and forwards the request. The key is read once, at start, from the
0600 file named by ``CSP_E2E_LLM_PROVIDER_KEY_FILE``, so it stays out of every environment in the launch chain.

The upstream is Anthropic's API by default, or OpenRouter's Anthropic-compatible endpoint (``OPENROUTER``),
which takes the same requests but wants the key as a bearer token.

Request pipeline (``AuthProxy._handle``)::

    agent ──► 127.0.0.1:<port>
      1. bearer   Authorization: Bearer <b>, or x-api-key: <b>, compared in constant
                  time against every registered session ...... unknown  → 401
                                                               revoked  → 401, logged as after_close
      2. route    method + path in ROUTES; the query string
                  (?beta=true) passes through ................ 404, or 405 for a known path
      3. model    a POST body's model, and every model its server-side
                  fallbacks name, must be in the session's allowlist;
                  fallbacks "default" lets the API pick, so it is
                  refused .................................... 400 bad body, 403 other model
      4. headers  drop authorization, x-api-key, cookie, proxy-authorization and
                  hop-by-hop headers, then inject the real key the way the upstream
                  takes it: x-api-key, or Authorization: Bearer
      5. forward  one shared keep-alive client that keeps no cookies; no redirects,
                  no idle timeout; TLS checked against the operating system's trust
                  store
      6. stream   each upstream chunk goes to the agent as it arrives; SSE usage
                  events, or a JSON body's usage, add to the session's token counts,
                  and the reply names the model that answered it
      7. log      one JSON line per request: route, model, answered_model, status,
                  usage and the proxy's own overhead. Never bodies, bearers or keys.
                  answered_model can differ from model when the API falls back to
                  another model, and is null when the reply named none. status is
                  the one the agent got, or null when it got none because the
                  request was cancelled first; error then says why.

Why aiohttp: it is the one well-known asyncio package that provides both halves, a server that streams
responses (``aiohttp.web``) and a pooled keep-alive client (``aiohttp.ClientSession``). httpx is a client
only and would need starlette and uvicorn (or similar) for the server, and the standard library has no
asyncio HTTP server or client.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import ssl
import stat
import time
from collections.abc import Awaitable, Mapping
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import aiohttp
import truststore
from aiohttp import web
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

KEY_FILE_ENV = "CSP_E2E_LLM_PROVIDER_KEY_FILE"


@dataclass(frozen=True)
class Upstream:
    """Where the proxy forwards requests, and how that service takes the key."""

    name: str
    base_url: str
    credential: Literal["x-api-key", "bearer"] = "x-api-key"
    key_prefix: str | None = None
    """The prefix of this service's keys. The proxy refuses to start with another known service's key, so a key
    file pointed at the wrong service never sends one service's key to the other."""


ANTHROPIC = Upstream("Anthropic", "https://api.anthropic.com", "x-api-key", "sk-ant-")
# OpenRouter's Anthropic-compatible endpoint. Its own docs give Claude Code this base URL and the key as a bearer
# token; it reads an x-api-key header as a credential meant for Anthropic.
OPENROUTER = Upstream("OpenRouter", "https://openrouter.ai/api", "bearer", "sk-or-")
UPSTREAMS = {"anthropic": ANTHROPIC, "openrouter": OPENROUTER}

# Paths match exactly. Any query string is passed through unchanged: Claude Code's beta Messages client
# calls /v1/messages?beta=true.
ROUTES = frozenset({("POST", "/v1/messages"), ("POST", "/v1/messages/count_tokens"), ("GET", "/v1/models")})
_ROUTE_PATHS = frozenset(path for _, path in ROUTES)

_CREDENTIAL_HEADERS = frozenset({"authorization", "x-api-key", "cookie", "proxy-authorization"})
_HOP_BY_HOP = frozenset(
    {"connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade"}
)
# Set by aiohttp's client for the upstream hop. Accept-Encoding is replaced with identity, so the bytes the
# agent receives are the bytes the upstream sent and the usage parser reads plain text. Content-Encoding is
# dropped because aiohttp's server has already decoded the request body the proxy forwards.
_CLIENT_SET = frozenset({"host", "content-length", "expect", "accept-encoding", "content-encoding"})
_RESPONSE_DROPPED = _HOP_BY_HOP | {"content-length", "content-encoding"}

# The Messages API's own request size limit. aiohttp's default, 1 MiB, is smaller than a long conversation.
MAX_REQUEST_BYTES = 32 * 1024 * 1024

# No total or read timeout: a stream can sit idle for a long time while the model thinks. Only the TCP
# connect is bounded, at aiohttp's default.
UPSTREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=None)


def system_tls() -> ssl.SSLContext:
    """A TLS client context that verifies chain and hostname against the operating system's trust store."""
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


class KeyFileError(RuntimeError):
    """CSP_E2E_LLM_PROVIDER_KEY_FILE is unset, or names a file the proxy won't take the key from."""


def read_api_key() -> str:
    """Return the real API key from the file named by CSP_E2E_LLM_PROVIDER_KEY_FILE.

    The file must be a regular file owned by this user, with no group or other permissions (0600 or
    0400). There is deliberately no way to pass the key in an environment variable.
    """
    name = os.environ.get(KEY_FILE_ENV)
    if not name:
        raise KeyFileError(f"{KEY_FILE_ENV} is not set; point it at a file that holds the API key, with mode 0600")
    path = Path(name).expanduser()
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise KeyFileError(f"{KEY_FILE_ENV}={path} is not a regular file")
        if info.st_uid != os.getuid():
            raise KeyFileError(f"{KEY_FILE_ENV}={path} is owned by another user")
        if info.st_mode & 0o077:
            mode = stat.S_IMODE(info.st_mode)
            raise KeyFileError(f"{KEY_FILE_ENV}={path} has mode {mode:04o}; run: chmod 600 {path}")
        key = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise KeyFileError(f"{KEY_FILE_ENV}={path}: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise KeyFileError(f"{KEY_FILE_ENV}={path} is not UTF-8 text") from None
    if not key:
        raise KeyFileError(f"{KEY_FILE_ENV}={path} is empty")
    return key


def check_key_matches(upstream: Upstream, key: str) -> None:
    """Refuse a key that belongs to another known service. An upstream with no key prefix accepts any key."""
    if upstream.key_prefix is None:
        return
    for other in UPSTREAMS.values():
        if other.key_prefix not in (None, upstream.key_prefix) and key.startswith(other.key_prefix):
            raise KeyFileError(
                f"{KEY_FILE_ENV} holds an {other.name} key, but the proxy forwards to {upstream.name}; "
                f"point {KEY_FILE_ENV} at a file with your {upstream.name} key"
            )


@dataclass
class Usage:
    """Token counts, as the Messages API reports them."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def observe(self, raw: object) -> None:
        """Take in a usage object from one response. Counts within a stream are cumulative, so keep the largest."""
        if not isinstance(raw, dict):
            return
        for name in _USAGE_FIELDS:
            value = raw.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value > getattr(self, name):
                setattr(self, name, value)

    def add(self, other: Usage) -> None:
        for name in _USAGE_FIELDS:
            setattr(self, name, getattr(self, name) + getattr(other, name))


_USAGE_FIELDS = tuple(f.name for f in fields(Usage))


class SseUsage:
    """Read usage and the answering model out of an SSE stream as it passes through.

    Usage comes from message_start and message_delta events. The model is message_start's, until a fallback content
    block hands the reply over to another model (server-side fallback), which names it.

    A chunk may end anywhere: inside an event, a line or a UTF-8 sequence. Lines end in LF or CRLF; the
    API never sends the bare-CR line endings the SSE spec also allows, and they are not handled.
    """

    def __init__(self) -> None:
        self.usage = Usage()
        self.model: str | None = None
        self._partial_line = b""
        self._data: list[bytes] = []

    def feed(self, chunk: bytes) -> None:
        *lines, self._partial_line = (self._partial_line + chunk).split(b"\n")
        for line in lines:
            line = line.removesuffix(b"\r")
            if not line:
                self._dispatch()
            elif line.startswith(b"data:"):
                self._data.append(line[5:].removeprefix(b" "))

    def _dispatch(self) -> None:
        data, self._data = b"\n".join(self._data), []
        if not data:
            return
        try:
            event = json.loads(data)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "message_start" and isinstance(message := event.get("message"), dict):
            self.usage.observe(message.get("usage"))
            self._answered_by(message.get("model"))
        elif kind == "message_delta":
            self.usage.observe(event.get("usage"))
        elif kind == "content_block_start" and isinstance(block := event.get("content_block"), dict):
            if block.get("type") == "fallback" and isinstance(to := block.get("to"), dict):
                self._answered_by(to.get("model"))

    def _answered_by(self, model: object) -> None:
        if isinstance(model, str):
            self.model = model


def _json_reply(body: bytes | bytearray) -> tuple[Usage, str | None]:
    """A JSON reply's usage and the model that answered, which its top-level model names."""
    usage = Usage()
    try:
        payload = json.loads(body)
    except ValueError:
        return usage, None
    if not isinstance(payload, dict):
        return usage, None
    usage.observe(payload.get("usage"))
    model = payload.get("model")
    return usage, model if isinstance(model, str) else None


@dataclass(eq=False)
class ProxySession:
    """One agent session's bearer, model allowlist and what it has used. Created by AuthProxy.register."""

    name: str
    models: frozenset[str]
    bearer: str = field(repr=False)
    usage: Usage = field(default_factory=Usage)
    requests: int = 0
    """Requests forwarded to the upstream."""
    records: list[dict[str, Any]] = field(default_factory=list)
    """This session's log lines, in order."""
    revoked: bool = False
    _inflight: set[asyncio.Task[Any]] = field(default_factory=set, init=False, repr=False)


class AuthProxy:
    """The proxy server. Use ``async with AuthProxy() as proxy:``, or call start() and close().

    ``base_url`` is the agent's ANTHROPIC_BASE_URL once started. ``upstream`` is ANTHROPIC, OPENROUTER, or a
    plain base URL, which takes the key as x-api-key. ``tls`` replaces the operating system's trust store for the
    upstream connection; only tests need it. With ``log_path`` set, every log line is also appended to that file
    as JSON.

    ``upstream_certificate`` holds the host, issuer and subject of the upstream's TLS certificate, from the first
    HTTPS connection.
    """

    def __init__(
        self, *, upstream: Upstream | str = ANTHROPIC, log_path: Path | None = None, tls: ssl.SSLContext | None = None
    ) -> None:
        self.base_url = ""
        self.upstream = Upstream("custom", upstream) if isinstance(upstream, str) else upstream
        self.upstream_certificate: dict[str, str] | None = None
        self._upstream_url = self.upstream.base_url.rstrip("/")
        self._tls = tls
        self._log_path = log_path
        self._sessions: list[ProxySession] = []
        self._api_key = ""
        self._client: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> AuthProxy:
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        key = read_api_key()
        check_key_matches(self.upstream, key)
        self._api_key = key
        app = web.Application(client_max_size=MAX_REQUEST_BYTES)
        app.router.add_route("*", "/{path:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=5, handler_cancellation=True)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        host, port = self._runner.addresses[0][:2]
        self.base_url = f"http://{host}:{port}"
        connector = aiohttp.TCPConnector(ssl=self._tls or system_tls())
        # Every session shares this client, so a cookie the upstream set for one session would ride along on the
        # next session's requests. The dummy jar keeps none; connections are still pooled.
        self._client = aiohttp.ClientSession(
            connector=connector, timeout=UPSTREAM_TIMEOUT, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()
        )

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._client is not None:
            await self._client.close()
            self._client = None

    def register(self, *, main_model: str, alias_map: Mapping[str, str], name: str | None = None) -> ProxySession:
        """Open a session whose bearer may use the main model and every model ID the alias map pins."""
        name = name or f"session-{len(self._sessions) + 1}"
        if any(s.name == name for s in self._sessions):
            raise ValueError(f"a proxy session named {name!r} already exists")
        models = frozenset({main_model, *alias_map.values()})
        session = ProxySession(name=name, models=models, bearer="csp-e2e-" + secrets.token_urlsafe(32))
        self._sessions.append(session)
        self._log(session, event="registered", models=sorted(models))
        return session

    def revoke(self, session: ProxySession) -> None:
        """Refuse the bearer immediately and cancel its in-flight upstream requests.

        The revoked summary is logged after every forward finishes cleanup and records its usage. On an
        interrupted response, usage includes only counts the upstream sent before cancellation.
        Each later attempt with the bearer is logged as after_close.
        """
        if not session.revoked:
            session.revoked = True
            for task in session._inflight:
                task.cancel()
            if not session._inflight:
                self._log_revoked(session)

    def _log_revoked(self, session: ProxySession) -> None:
        self._log(session, event="revoked", requests=session.requests, usage=asdict(session.usage))

    def _session_for(self, headers: CIMultiDictProxy[str]) -> ProxySession | None:
        scheme, _, token = headers.get("authorization", "").partition(" ")
        presented = token.strip() if scheme.lower() == "bearer" else headers.get("x-api-key", "")
        if not presented:
            return None
        candidate = presented.encode()
        found = None
        # Compare against every session, without stopping at a match, so timing doesn't reveal which one matched.
        for session in self._sessions:
            if hmac.compare_digest(candidate, session.bearer.encode()):
                found = session
        return found

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        started = time.perf_counter()
        method, path = request.method, request.rel_url.raw_path
        meta: dict[str, Any] = {"method": method, "route": path[:200]}
        session = self._session_for(request.headers)
        if session is None:
            return self._refuse(None, meta, 401, "authentication_error", "unknown bearer", event="unauthenticated")
        if session.revoked:
            return self._refuse(session, meta, 401, "authentication_error", "session is closed", event="after_close")
        if (method, path) not in ROUTES:
            reason = f"{method} {meta['route']} is not allowed"
            if path in _ROUTE_PATHS:
                return self._refuse(session, meta, 405, "invalid_request_error", reason)
            return self._refuse(session, meta, 404, "not_found_error", reason)
        try:
            body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return self._refuse(session, meta, 413, "request_too_large", "request body is too large")
        if method == "POST":
            requested = _requested_models(body)
            if requested is None:
                return self._refuse(session, meta, 400, "invalid_request_error", "body must be JSON with a model")
            model, fallbacks = requested
            meta["model"] = model[:200]
            if model not in session.models:
                return self._refuse(session, meta, 403, "permission_error", f"model {model[:200]} is not allowed")
            if fallbacks is not None and (reason := _fallback_refusal(fallbacks, session.models)) is not None:
                return self._refuse(session, meta, 403, "permission_error", reason)
        if session.revoked:  # closed while the body was arriving
            return self._refuse(session, meta, 401, "authentication_error", "session is closed", event="after_close")
        return await self._forward(request, session, body, meta, started)

    async def _forward(
        self, request: web.Request, session: ProxySession, body: bytes, meta: dict[str, Any], started: float
    ) -> web.StreamResponse:
        assert self._client is not None, "AuthProxy.start() was not called"
        path = request.rel_url.raw_path
        query = request.rel_url.raw_query_string
        url = URL(self._upstream_url + path + (f"?{query}" if query else ""), encoded=True)
        headers = _upstream_headers(request.headers, self._api_key, self.upstream.credential)
        overhead: dict[str, float] = {}
        meta["overhead_ms"] = overhead
        # Stays None if the request is cancelled before the upstream's status line arrives, so every request line
        # has a status, null when the agent got none.
        meta["status"] = None
        sse: SseUsage | None = None
        json_body: bytearray | None = None
        response: web.StreamResponse | None = None
        task = asyncio.current_task()
        assert task is not None
        session._inflight.add(task)
        session.requests += 1
        sent = time.perf_counter()
        overhead["to_upstream"] = _ms(started, sent)
        try:
            async with self._client.request(
                request.method, url, headers=headers, data=body or None, allow_redirects=False
            ) as upstream:
                meta["status"] = upstream.status
                meta["upstream_headers_ms"] = _ms(sent, time.perf_counter())
                if self.upstream_certificate is None and url.scheme == "https":
                    self._record_certificate(url.host or "", upstream)
                meta["stream"] = upstream.headers.get("content-type", "").startswith("text/event-stream")
                if meta["stream"]:
                    sse = SseUsage()
                elif path == "/v1/messages":
                    json_body = bytearray()
                response = web.StreamResponse(
                    status=upstream.status, reason=upstream.reason, headers=_downstream_headers(upstream.headers)
                )
                if not await _to_agent(response.prepare(request)):
                    meta["error"] = "agent_disconnected"
                    return response
                async for chunk in upstream.content.iter_any():
                    received = time.perf_counter()
                    if sse is not None:
                        sse.feed(chunk)
                    elif json_body is not None:
                        json_body += chunk
                    if not await _to_agent(response.write(chunk)):
                        meta["error"] = "agent_disconnected"
                        break
                    if "first_byte" not in overhead:
                        overhead["first_byte"] = _ms(received, time.perf_counter())
        except asyncio.CancelledError:
            transport = request.transport
            if session.revoked:
                meta["error"] = "session_revoked"
            elif transport is None or transport.is_closing():
                meta["error"] = "agent_disconnected"
            else:
                meta["error"] = "cancelled"
            # Revocation can happen while the agent is still connected. Terminate the response so it cannot
            # mistake the interrupted body for a complete one; the upstream context has already closed.
            if transport is not None:
                transport.close()
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            meta["error"] = type(exc).__name__
            if response is None:
                meta["status"] = 502
                return _error(502, "api_error", f"upstream request failed ({type(exc).__name__})")
            # The status line has gone out. Close the connection instead of ending the body cleanly, so the
            # agent sees a truncated stream rather than one that looks complete.
            if request.transport is not None:
                request.transport.close()
        finally:
            meta["total_ms"] = _ms(started, time.perf_counter())
            if path == "/v1/messages":
                answered: str | None = None
                if sse is not None:
                    usage, answered = sse.usage, sse.model
                elif json_body:
                    usage, answered = _json_reply(json_body)
                else:
                    usage = Usage()
                session.usage.add(usage)
                meta["usage"] = asdict(usage)
                meta["answered_model"] = answered[:200] if answered is not None else None
            self._log(session, event="request", **meta)
            session._inflight.remove(task)
            if session.revoked and not session._inflight:
                self._log_revoked(session)
        return response

    def _record_certificate(self, host: str, upstream: aiohttp.ClientResponse) -> None:
        """Keep and log who issued the upstream's certificate. A network that inspects TLS shows up here."""
        # A reply that arrived whole has already given its connection back to the pool, so upstream.connection
        # can be None by now. The response keeps the connection's protocol, whose transport still holds the TLS
        # details. _protocol is aiohttp's own attribute; the issuer test fails if an upgrade renames it.
        if upstream.connection is not None:
            protocol = upstream.connection.protocol
        else:
            protocol = getattr(upstream, "_protocol", None)  # pyright: ignore[reportAny]
        transport = protocol.transport if protocol is not None else None
        tls = transport.get_extra_info("ssl_object") if transport is not None else None
        cert = tls.getpeercert() if tls is not None else None
        if not cert:
            return
        issuer = dict(pair[0] for pair in cert.get("issuer", ()))
        subject = dict(pair[0] for pair in cert.get("subject", ()))
        names = (issuer.get("organizationName"), issuer.get("commonName"))
        self.upstream_certificate = {
            "host": host,
            "issuer": " / ".join(name.strip() for name in names if name and name.strip()),
            "subject": subject.get("commonName", "").strip(),
        }
        self._log(None, event="upstream_tls", **self.upstream_certificate)

    def _refuse(
        self,
        session: ProxySession | None,
        meta: dict[str, Any],
        status: int,
        error_type: str,
        reason: str,
        event: str = "refused",
    ) -> web.Response:
        self._log(session, event=event, **meta, status=status, reason=reason)
        return _error(status, error_type, reason)

    def _log(self, session: ProxySession | None, **entry: Any) -> None:
        record = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "session": session.name if session is not None else None,
            **entry,
        }
        if session is not None:
            session.records.append(record)
        if self._log_path is not None:
            with self._log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps(record) + "\n")


def _requested_models(body: bytes) -> tuple[str, object] | None:
    """The body's model and its server-side ``fallbacks`` field (None when absent), or None without a model."""
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    model = payload.get("model")
    return (model, payload.get("fallbacks")) if isinstance(model, str) else None


def _fallback_refusal(fallbacks: object, allowed: frozenset[str]) -> str | None:
    """Why the proxy refuses a ``fallbacks`` field, or None when every model it names is allowed.

    With server-side fallback the API reruns a refused request on another model. ``"default"`` lets the API choose
    that model, so it could be any; a list names each model, as ``{"model": ...}``.
    """
    if not isinstance(fallbacks, list):
        return 'fallbacks must list allowed models; with "default" the API could pick any model'
    for entry in fallbacks:
        name = entry.get("model") if isinstance(entry, dict) else None
        if not isinstance(name, str):
            return "each fallback must name its model"
        if name not in allowed:
            return f"fallback model {name[:200]} is not allowed"
    return None


def _upstream_headers(
    incoming: CIMultiDictProxy[str], api_key: str, credential: Literal["x-api-key", "bearer"]
) -> CIMultiDict[str]:
    named_by_connection = {token.strip().lower() for token in incoming.get("connection", "").split(",")}
    dropped = _CREDENTIAL_HEADERS | _HOP_BY_HOP | _CLIENT_SET | named_by_connection
    headers = CIMultiDict((name, value) for name, value in incoming.items() if name.lower() not in dropped)
    headers["accept-encoding"] = "identity"
    # The agent's own authorization and x-api-key headers were dropped above, so only the real key goes out.
    if credential == "bearer":
        headers["authorization"] = f"Bearer {api_key}"
    else:
        headers["x-api-key"] = api_key
    return headers


def _downstream_headers(upstream: CIMultiDictProxy[str]) -> CIMultiDict[str]:
    return CIMultiDict((name, value) for name, value in upstream.items() if name.lower() not in _RESPONSE_DROPPED)


async def _to_agent(write: Awaitable[object]) -> bool:
    """Await a write to the agent's connection; False when the agent has gone away."""
    try:
        await write
    except ConnectionResetError:
        return False
    return True


def _error(status: int, error_type: str, message: str) -> web.Response:
    """An error in the Messages API's shape, so the agent's client reports it like any other API error."""
    return web.json_response(
        {"type": "error", "error": {"type": error_type, "message": f"csp-e2e proxy: {message}"}}, status=status
    )


def _ms(start: float, end: float) -> float:
    return round((end - start) * 1000, 3)
