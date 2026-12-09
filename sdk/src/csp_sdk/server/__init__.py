"""Reusable JSON-RPC server over newline-delimited UTF-8 stdio."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

from csp_sdk.model.documents import dump
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line, error_response
from csp_sdk.rpc.wire import MAX_MESSAGE_BYTES

if TYPE_CHECKING:
    from typing import BinaryIO

    from csp_sdk.backend import Backend


def serve_streams(
    backend: Backend,
    source: BinaryIO,
    destination: BinaryIO,
    *,
    strict: bool = False,
) -> None:
    """Serve bounded frames on injected streams without closing caller-owned handles.

    Strict serving raises when a backend error breaks the error contract, for conformance suites.
    """
    dispatcher = Dispatcher(backend, strict=strict)
    while raw := source.readline(MAX_MESSAGE_BYTES + 1):
        if len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
            destination.write(dump(error_response(None, -32700, "Invalid frame")) + b"\n")
            destination.flush()
            return
        response = dispatch_line(dispatcher, raw)
        if response is not None:
            encoded = json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
                "utf-8", errors="backslashreplace"
            )
            if len(encoded) + 1 > MAX_MESSAGE_BYTES:
                replies = response if isinstance(response, list) else [response]
                errors = [error_response(reply["id"], -32603, "Response exceeds transport limit") for reply in replies]
                encoded = json.dumps(
                    errors if isinstance(response, list) else errors[0],
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8", errors="backslashreplace")
                if len(encoded) + 1 > MAX_MESSAGE_BYTES:
                    return
            destination.write(encoded + b"\n")
            destination.flush()


def serve_stdio(backend: Backend) -> None:
    """Run a backend using protocol messages on stdout and caller diagnostics on stderr."""
    serve_streams(backend, sys.stdin.buffer, sys.stdout.buffer)
