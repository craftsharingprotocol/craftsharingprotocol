"""A local stand-in for the Anthropic API that records every request it receives."""

from __future__ import annotations

import asyncio
import json
import shutil
import ssl
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from multidict import CIMultiDict

MODEL = "claude-sonnet-5-5"
REPLY_TEXT = "fake upstream reply text"

# The default stream's usage: message_start carries the input side and a placeholder output count,
# message_delta the final output count.
STREAM_USAGE = {"input_tokens": 25, "output_tokens": 15, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 7}
MESSAGE_USAGE = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 2}

CUT = object()
"""A script step that drops the connection in the middle of the body."""


TLS_ISSUER = "CSP e2e test CA"


def self_signed_tls(directory: Path) -> tuple[ssl.SSLContext, Path]:
    """A server TLS context with a fresh self-signed certificate, and the certificate's path.

    No operating system trusts the certificate, so it stands in for a TLS-inspecting network's certificate. A
    client trusts it only when told to, with ssl.create_default_context(cafile=<the path>). Needs the openssl
    command, and skips the test without it.
    """
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("needs the openssl command to make a self-signed certificate")
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
        + ["-subj", f"/O={TLS_ISSUER}/CN=127.0.0.1", "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(cert, key)
    return server, cert


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


def default_script() -> list[Any]:
    start_usage = {**STREAM_USAGE, "output_tokens": 1}
    message = {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
    }
    block = {"type": "text", "text": ""}
    return [
        sse("message_start", {"type": "message_start", "message": {**message, "usage": start_usage}}),
        sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": block}),
        sse("ping", {"type": "ping"}),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": REPLY_TEXT}},
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        sse(
            "message_delta",
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 15}},
        ),
        sse("message_stop", {"type": "message_stop"}),
    ]


@dataclass
class Received:
    method: str
    path: str
    query: str
    headers: CIMultiDict[str]
    body: bytes
    peer: tuple[str, int]
    """The client end of the connection the request arrived on."""


class FakeUpstream:
    """Serves the three proxied routes on 127.0.0.1.

    ``script`` drives a streamed POST /v1/messages: each bytes step is written as one chunk, an
    asyncio.Event step is waited on, a float step is slept for, and CUT drops the connection. ``respond``,
    when set, answers every request instead. With ``tls`` (see self_signed_tls) it serves HTTPS.
    """

    def __init__(self, script: list[Any] | None = None, *, tls: ssl.SSLContext | None = None) -> None:
        self.script = default_script() if script is None else script
        self.respond: Callable[[web.Request], Awaitable[web.StreamResponse]] | None = None
        self.received: list[Received] = []
        self.base_url = ""
        self._tls = tls
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> FakeUpstream:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_route("*", "/{path:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1, handler_cancellation=True)
        await self._runner.setup()
        await web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=self._tls).start()
        host, port = self._runner.addresses[0][:2]
        self.base_url = f"{'https' if self._tls else 'http'}://{host}:{port}"
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self._runner is not None
        await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        assert request.transport is not None
        self.received.append(
            Received(
                method=request.method,
                path=request.rel_url.raw_path,
                query=request.rel_url.raw_query_string,
                headers=request.headers.copy(),
                body=body,
                peer=request.transport.get_extra_info("peername")[:2],
            )
        )
        if self.respond is not None:
            return await self.respond(request)
        route = (request.method, request.rel_url.raw_path)
        if route == ("POST", "/v1/messages"):
            if json.loads(body).get("stream"):
                return await self._stream(request)
            content = [{"type": "text", "text": REPLY_TEXT}]
            reply = {"id": "msg_fake", "type": "message", "model": MODEL, "content": content, "usage": MESSAGE_USAGE}
            return web.json_response(reply)
        if route == ("POST", "/v1/messages/count_tokens"):
            return web.json_response({"input_tokens": 42})
        if route == ("GET", "/v1/models"):
            return web.json_response({"data": [{"type": "model", "id": MODEL}], "has_more": False})
        return web.json_response({"type": "error", "error": {"type": "not_found_error"}}, status=404)

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"content-type": "text/event-stream", "request-id": "req_fake"})
        await response.prepare(request)
        for step in self.script:
            if isinstance(step, bytes):
                await response.write(step)
            elif isinstance(step, asyncio.Event):
                await step.wait()
            elif isinstance(step, float):
                await asyncio.sleep(step)
            elif step is CUT:
                assert request.transport is not None
                request.transport.close()
                return response
        await response.write_eof()
        return response
