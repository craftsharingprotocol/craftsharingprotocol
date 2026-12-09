"""Bounded synchronous JSON-RPC sessions over a trusted subprocess's stdio."""

import json
import math
import os
import re
import subprocess
from collections.abc import Callable
from contextlib import suppress
from queue import Empty, Queue
from threading import Lock, Thread
from typing import Protocol, cast

from csp_sdk.backend import BackendAddressing
from csp_sdk.backend.operations import StdioRegistration
from csp_sdk.errors import (
    ErrorDetails,
    InvalidParameterError,
    OperationError,
    TransportError,
)
from csp_sdk.rpc.discovery import LOCAL_LIMITS, DiscoveryLimits
from csp_sdk.rpc.methods import READ_METHODS
from csp_sdk.rpc.wire import ERROR_NAMES, MAX_MESSAGE_BYTES

PROCESS_EXIT_TIMEOUT = 1.0
MAX_JSON_DEPTH = 128
INVALID_REQUEST = -32600
REJECTION_ERRORS = {INVALID_REQUEST: "ProtocolError", -32601: "ProtocolError", -32602: "InvalidParameter"}


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _invalid_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _bounded_depth(value: object) -> None:
    pending = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > MAX_JSON_DEPTH:
            raise ValueError("message nesting exceeds the transport limit")
        values = (
            current.values() if isinstance(current, dict) else current if isinstance(current, (list, tuple)) else ()
        )
        pending.extend((child, depth + 1) for child in values if isinstance(child, (dict, list, tuple)))


def _failure(error: dict) -> OperationError:
    number = error["code"]
    code = ERROR_NAMES.get(number) or REJECTION_ERRORS.get(number) or "RemoteError"
    raw_data = error.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else {}
    if code == "RemoteError":
        reference = data.get("diagnostic_id")
        data = (
            {"diagnostic_id": reference}
            if isinstance(reference, str) and re.fullmatch(r"[0-9a-f]{32}", reference)
            else {}
        )
    failure = OperationError.from_code(code, cast("str", error["message"]), details=ErrorDetails.decode(data))
    failure.rpc_code = number
    if code == "RemoteError":
        failure.remote_data = raw_data
    return failure


class StdioSession:
    """Serialize requests, enforce deadlines, and retire a process after uncertain transport failures."""

    def __init__(self, registration: StdioRegistration, *, timeout: float = 30.0) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        self.registration = registration
        self._timeout = timeout
        self._lock = Lock()
        self._next_id = 0
        self._closed = False
        self._limits = LOCAL_LIMITS
        try:
            self._process = subprocess.Popen(  # noqa: S603  # The caller supplies trusted local argv.
                registration.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
            )
        except OSError as exc:
            raise TransportError("backend process could not start") from exc

    @property
    def limits(self) -> DiscoveryLimits:
        """Request limits checked before sending: the local limits, narrowed by any the backend advertised."""
        return self._limits

    def narrow_limits(self, advertised: DiscoveryLimits | None) -> None:
        """Adopt the smaller of each current and advertised request limit."""
        with self._lock:
            self._limits = self._limits.within(advertised)

    def close(self) -> None:
        """Stop and reap the child, including one blocked on input or output."""
        if self._closed:
            return
        self._closed = True
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=PROCESS_EXIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        if self._process.stdin is not None:
            self._process.stdin.close()
        if self._process.stdout is not None:
            self._process.stdout.close()

    def _exchange(
        self,
        payload: bytes,
        outcome: Queue[bytes | OSError | ValueError],
        on_sent: Callable[[bytes], None] | None = None,
    ) -> None:
        try:
            if self._process.stdin is None or self._process.stdout is None:
                raise OSError("backend pipes are unavailable")
            pending = memoryview(payload)
            while pending:
                written = self._process.stdin.write(pending)
                if not written:
                    raise OSError("backend input pipe closed")
                pending = pending[written:]
            if on_sent is not None:
                try:
                    on_sent(payload)
                except Exception as exc:
                    raise OSError("request capture failed") from exc
            parts: list[bytes] = []
            remaining = MAX_MESSAGE_BYTES + 1
            while remaining:
                chunk = os.read(self._process.stdout.fileno(), min(remaining, 65536))
                parts.append(chunk)
                remaining -= len(chunk)
                if not chunk or b"\n" in chunk:
                    break
            outcome.put(b"".join(parts))
        except (OSError, ValueError) as exc:
            outcome.put(exc)

    def request(self, method: str, params: dict[str, object]) -> object:
        """Exchange one request without retrying; a retryable failure leaves a mutation's effect unknown."""
        return self._request(method, params, raw_response=False)

    def request_raw(
        self,
        method: str,
        params: dict[str, object],
        *,
        on_sent: Callable[[bytes], None] | None = None,
    ) -> bytes:
        """Return original response bytes; on_sent receives request bytes after a complete write."""
        return cast("bytes", self._request(method, params, raw_response=True, on_sent=on_sent))

    def request_batch_raw(
        self, method: str, params: list[dict[str, object]], *, on_sent: Callable[[bytes], None] | None = None
    ) -> bytes:
        """Exchange read calls with zero-based positional IDs and retain the complete batch response."""
        return cast("bytes", self._request_batch(method, params, raw_response=True, on_sent=on_sent))

    def _request_batch(
        self,
        method: str,
        params: list[dict[str, object]],
        *,
        raw_response: bool,
        on_sent: Callable[[bytes], None] | None = None,
    ) -> object:
        if (
            method not in READ_METHODS
            or not isinstance(params, list)
            or not params
            or any(not isinstance(item, dict) for item in params)
        ):
            raise InvalidParameterError("a batch requires parameter objects for one read method")
        if len(params) > self._limits.max_batch_items:
            raise InvalidParameterError(
                f"Batch has {len(params)} calls. The maximum is {self._limits.max_batch_items}."
            )
        return self._request(method, params, raw_response=raw_response, on_sent=on_sent)

    def request_batch(self, method: str, params: list[dict[str, object]]) -> list[object | OperationError]:
        """Return read outcomes in request order, retaining individual application errors."""
        responses = cast("list[dict]", self._request_batch(method, params, raw_response=False))
        ordered = sorted(responses, key=lambda item: item["id"])
        outcomes: list[object | OperationError] = []
        for identity, response in enumerate(ordered):
            try:
                outcomes.append(_response_value(response, identity))
            except OperationError as exc:
                outcomes.append(exc)
        return outcomes

    def _request(
        self,
        method: str,
        params: dict[str, object] | list[dict[str, object]],
        *,
        raw_response: bool,
        on_sent: Callable[[bytes], None] | None = None,
    ) -> object:
        with self._lock:
            if self._closed:
                raise TransportError("backend connection is closed")
            batch = isinstance(params, list)
            calls = []
            ids: set[int] = set()
            if not batch:
                self._next_id += 1
            for index, item in enumerate(params if isinstance(params, list) else [params]):
                identity = index if batch else self._next_id
                ids.add(identity)
                calls.append({"jsonrpc": "2.0", "id": identity, "method": method, "params": item})
            try:
                _bounded_depth(calls if batch else calls[0])
                payload = (
                    json.dumps(
                        calls if batch else calls[0], ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    ).encode("utf-8", errors="backslashreplace")
                    + b"\n"
                )
            except (TypeError, ValueError, RecursionError) as exc:
                raise InvalidParameterError("request is not serializable JSON") from exc
            if len(payload) > self._limits.max_message_bytes:
                raise InvalidParameterError(
                    f"Request has {len(payload)} bytes. The maximum is {self._limits.max_message_bytes}."
                )
            outcome: Queue[bytes | OSError | ValueError] = Queue(maxsize=1)
            worker = Thread(target=self._exchange, args=(payload, outcome, on_sent), daemon=True)
            worker.start()
            try:
                raw = outcome.get(timeout=self._timeout)
                if isinstance(raw, (OSError, ValueError)):
                    raise raw
                try:
                    result = self._response(raw, batch_ids=ids if batch else None)
                except OperationError:
                    if not raw_response or batch:
                        raise
                    result = None
            except (Empty, OSError, ValueError, UnicodeError, RecursionError) as exc:
                self.close()
                worker.join(timeout=PROCESS_EXIT_TIMEOUT)
                raise TransportError("backend response was not confirmed; connection closed") from exc
            return raw if raw_response else result

    def _response(self, raw: bytes, *, batch_ids: set[int] | None = None) -> object:
        if not raw.endswith(b"\n") or len(raw) > MAX_MESSAGE_BYTES or raw.count(b"\n") != 1:
            raise ValueError("missing newline, invalid framing, or oversized response")
        response = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        _bounded_depth(response)
        if batch_ids is not None:
            if (
                isinstance(response, dict)
                and response.get("id", False) is None
                and isinstance(response.get("error"), dict)
                and response["error"].get("code") == INVALID_REQUEST
            ):
                return _response_value(response, None)
            if not isinstance(response, list) or len(response) != len(batch_ids):
                raise ValueError("batch response count differs from request")
            seen = set()
            for item in response:
                if not isinstance(item, dict) or type(item.get("id")) is not int:
                    raise ValueError("invalid batch response ID")
                identity = item["id"]
                if identity not in batch_ids or identity in seen:
                    raise ValueError("unknown or duplicate batch response ID")
                seen.add(identity)
                with suppress(OperationError):
                    _response_value(item, identity)
            return response
        return _response_value(response, self._next_id)


def _response_value(response: object, identity: int | None) -> object:
    """Validate one decoded JSON-RPC response and return its result or raise its error."""
    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
        raise ValueError("invalid JSON-RPC response")
    if "id" not in response or type(response["id"]) is not type(identity) or response["id"] != identity:
        raise ValueError("response ID differs from request")
    if set(response) == {"jsonrpc", "id", "result"}:
        return response["result"]
    if set(response) != {"jsonrpc", "id", "error"}:
        raise ValueError("response must contain exactly one result or error")
    error = response["error"]
    if (
        not isinstance(error, dict)
        or not {"code", "message"} <= error.keys()
        or error.keys() - {"code", "message", "data"}
        or type(error["code"]) is not int
        or not isinstance(error["message"], str)
    ):
        raise ValueError("invalid JSON-RPC error")
    raise _failure(error)


class _Registration(Protocol):
    @property
    def addressing(self) -> BackendAddressing:
        """The trusted local address policy this registration answers for."""
        ...


class RpcSession(Protocol):
    """One bounded JSON-RPC exchange channel, satisfied by stdio and HTTP sessions."""

    @property
    def registration(self) -> _Registration:
        """The trusted address binding this session was opened with."""
        ...

    @property
    def limits(self) -> DiscoveryLimits:
        """Request limits the session checks before sending."""
        ...

    def request(self, method: str, params: dict[str, object]) -> object:
        """Exchange one request without retrying."""
        ...

    def request_batch(self, method: str, params: list[dict[str, object]]) -> list[object | OperationError]:
        """Exchange bounded read calls and return ordered results or individual errors."""
        ...

    def close(self) -> None:
        """Retire the session and release any held resource."""
        ...
