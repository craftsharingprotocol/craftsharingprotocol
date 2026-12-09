"""Serve a local browser interface over one locally launched stdio session."""

import json
import math
import re
import secrets
from contextlib import suppress
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import cast

from csp_sdk.client.stdio import RpcAssetRetrieval, rpc_whoami
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import ACTION_TEXT, ERROR_ACTIONS, JSONRPC_ACTIONS, OperationError
from csp_sdk.errors._codes import SEARCH_FAILURES
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri, craft_id, new_craft_id
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, MAX_BUNDLE_BYTES, File
from csp_sdk.rpc.errors import INVALID_PARAMS
from csp_sdk.rpc.methods import READ_METHODS, REPLAYABLE_METHODS, Method
from csp_sdk.rpc.wire import (
    ERROR_NAMES,
    MAX_MESSAGE_BYTES,
    decode_content,
    decode_fetch,
    encode_content,
    object_value,
    string,
)

from csp_inspector.discovery import Discovery
from csp_inspector.downloads import InspectorDownload
from csp_inspector.examples import ExampleProvider, NamedExamples, build_live_update
from csp_inspector.media import AUTO_PREVIEW_MAX_BYTES, PREVIEW_TYPES, PreviewTooLarge, preview_file
from csp_inspector.revisions import prepare_files, with_craft_id

MAX_REQUEST_BYTES = MAX_MESSAGE_BYTES
# Invalid params is looked up by its name; other JSON-RPC errors by their number.
ERROR_ACTION_TEXT = {code: ACTION_TEXT[action] for code, action in ERROR_ACTIONS.items()} | {
    str(number): ACTION_TEXT[action] for number, action in JSONRPC_ACTIONS.items() if number != INVALID_PARAMS
}


def _finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite JSON number")
    return number


def inspector_error(error: OperationError) -> dict:
    """Describe a local failure without inventing a backend response.

    After a retryable failure, a write may or may not have been applied. A final failure changed nothing.
    """
    return {
        "inspector_error": {
            "code": error.code,
            "message": str(error),
            "data": error.public_data(),
            "retryable": error.retryable,
        }
    }


def handler_for(
    session: StdioSession,
    discovery: Discovery,
    token: str,
    examples_provider: ExampleProvider,
    *,
    discovery_document: dict | None = None,
    download: InspectorDownload | None = None,
    named_examples: NamedExamples | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Bind one backend session to a loopback-only HTTP handler."""
    download = download or InspectorDownload(None)
    methods = discovery.methods
    named = {method: entries for method, entries in (named_examples or {}).items() if method in methods}
    style_nonce = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _json(self, status: HTTPStatus, value: object) -> None:
            self._respond(status, json.dumps(value).encode("utf-8"))

        def _respond(
            self, status: HTTPStatus, data: bytes, content_type: str = "application/json; charset=utf-8"
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _reject(self, status: HTTPStatus, message: str, code: str = "InvalidParameter") -> None:
            self._json(
                status,
                inspector_error(OperationError.from_code(code, message)),
            )

        def _origin(self) -> str:
            return f"http://127.0.0.1:{cast(ThreadingHTTPServer, self.server).server_port}"

        def _host_ok(self) -> bool:
            return self.headers.get("Host") == self._origin().removeprefix("http://")

        def do_GET(self) -> None:
            if not self._host_ok():
                self._reject(HTTPStatus.BAD_REQUEST, "invalid host", "PermissionDenied")
                return
            if self.path in ("/api/methods", "/api/methods?refresh=1"):
                refresh = self.path.endswith("?refresh=1")
                try:
                    examples = examples_provider.get(refresh=refresh)
                except OperationError as exc:
                    self._json(HTTPStatus.BAD_GATEWAY, inspector_error(download.explain(exc)))
                    return
                except CspError as exc:
                    self._reject(HTTPStatus.BAD_GATEWAY, str(exc))
                    return
                self._json(
                    HTTPStatus.OK,
                    {
                        "methods": tuple(methods),
                        "read_methods": [method for method in methods if method in READ_METHODS],
                        "replayable_methods": sorted(REPLAYABLE_METHODS.intersection(methods)),
                        "required_params": methods,
                        "parameters": discovery.parameters,
                        "schemas": discovery.schemas,
                        **({"discovery_document": discovery_document} if not refresh and discovery_document else {}),
                        "max_file_bytes": MAX_BUNDLE_BYTES,
                        "error_names": ERROR_NAMES,
                        "error_action_text": ERROR_ACTION_TEXT,
                        "search_failures": sorted(SEARCH_FAILURES),
                        "examples": examples,
                        "named_examples": named,
                        "preview_types": PREVIEW_TYPES if Method.CRAFT_ASSET_FETCH in methods else {},
                        "auto_preview_max_bytes": AUTO_PREVIEW_MAX_BYTES,
                    },
                )
                return
            assets = {
                "/": ("index.html", "text/html"),
                "/app.js": ("app.js", "text/javascript"),
                "/style.css": ("style.css", "text/css"),
                "/logo.svg": ("logos/craft-sharing-protocol.svg", "image/svg+xml"),
                "/store-mark.svg": ("logos/csp-store-mark.svg", "image/svg+xml"),
                "/yaml-editor.bundle.js": ("yaml-editor.bundle.js", "text/javascript"),
            }
            assets.update(
                (f"/frontend/{asset.name}", (f"frontend/{asset.name}", "text/javascript"))
                for asset in files("csp_inspector").joinpath("frontend").iterdir()
                if asset.name.endswith(".js")
            )
            if self.path not in assets:
                self._reject(HTTPStatus.NOT_FOUND, "not found", "NotFound")
                return
            name, mime = assets[self.path]
            data = files("csp_inspector").joinpath(name).read_bytes()
            if name == "index.html":
                data = data.replace(b"__TOKEN__", token.encode("ascii"))
                data = data.replace(b"__STYLE_NONCE__", style_nonce.encode("ascii"))
                data = data.replace(b"__CRAFT_DOCUMENT_FILENAME__", CRAFT_DOCUMENT_FILENAME.encode("ascii"))
                data = data.replace(b"__CRAFT_MANIFEST_FILENAME__", CRAFT_MANIFEST_FILENAME.encode("ascii"))
                data = data.replace(b"__CRAFT_INDEX_FILENAME__", CRAFT_INDEX_FILENAME.encode("ascii"))
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; img-src 'self' blob:; media-src blob:; frame-src blob:; "
                f"script-src 'self'; style-src 'self' 'nonce-{style_nonce}'; connect-src 'self'; "
                "base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def _identity(self, store: StoreUri) -> UserUri | None:
            if Method.WHOAMI not in methods:
                return None
            return rpc_whoami(session, str(store))

        def do_POST(self) -> None:
            if not self._host_ok() or self.path not in (
                "/api/request",
                "/api/identity",
                "/api/exchange",
                "/api/prepare",
                "/api/update-files",
                "/api/craft_id",
                "/api/file-preview",
            ):
                self._reject(HTTPStatus.NOT_FOUND, "not found", "NotFound")
                return
            origin = self._origin()
            if self.headers.get("X-CSP-Inspector-Token") != token or self.headers.get("Origin", origin) != origin:
                self._reject(HTTPStatus.FORBIDDEN, "forbidden", "PermissionDenied")
                return
            if self.headers.get_content_type() != "application/json":
                self._reject(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "JSON required")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_REQUEST_BYTES:
                self._reject(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "invalid request size")
                return
            try:
                request = json.loads(self.rfile.read(length), parse_float=_finite_number, parse_constant=_finite_number)
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._reject(HTTPStatus.BAD_REQUEST, "invalid JSON")
                return
            if self.path == "/api/identity":
                try:
                    fields = object_value(request, set(), {"craft_uri", "store_uri"})
                    if "craft_uri" in fields:
                        store = CraftUri.parse(string(fields["craft_uri"])).store
                    else:
                        store = StoreUri(string(fields["store_uri"]))
                    actor = self._identity(store)
                except OperationError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, inspector_error(exc))
                    return
                except (CspError, KeyError, TypeError, ValueError) as exc:
                    self._reject(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._json(HTTPStatus.OK, {"user_uri": actor})
                return
            if self.path == "/api/craft_id":
                try:
                    fields = object_value(request, set(), {"craft_id", "metadata"})
                    identity = craft_id(string(fields["craft_id"])) if "craft_id" in fields else new_craft_id()
                    identity_result: dict[str, object] = {"craft_id": identity}
                    if "metadata" in fields:
                        file = with_craft_id(
                            File(CRAFT_DOCUMENT_FILENAME, decode_content(fields["metadata"])), identity
                        )
                        identity_result["metadata"] = encode_content(file.path, file.content)
                except (CspError, ValueError, TypeError, RecursionError) as exc:
                    self._reject(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._json(HTTPStatus.OK, identity_result)
                return
            if self.path == "/api/file-preview":
                try:
                    if Method.CRAFT_ASSET_FETCH not in methods:
                        raise ValueError("file fetching is not advertised by backend")
                    content, media_type = preview_file(session, request, download.callback)
                except PreviewTooLarge as exc:
                    self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"size": exc.size})
                    return
                except OperationError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, inspector_error(download.explain(exc)))
                    return
                except (CspError, ValueError, TypeError, RecursionError) as exc:
                    self._reject(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._respond(HTTPStatus.OK, content, media_type)
                return
            if self.path == "/api/update-files":
                try:
                    if Method.CRAFT_UPDATE not in methods:
                        raise ValueError("update is not advertised by backend")
                    fields = object_value(request, {"craft_uri", "expected_index_digest"})
                    if not isinstance(fields["craft_uri"], str):
                        raise TypeError("choose a Craft URI first")
                    uri = CraftUri.parse(fields["craft_uri"])
                    expected = fields["expected_index_digest"]
                    if uri.digest:
                        raise ValueError("choose an unpinned Craft URI for this backend")
                    if not isinstance(expected, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", expected) is None:
                        raise ValueError("choose an index digest before loading files")
                    uri = replace(uri, store=examples_provider.store_resolver.canonical_store(uri.store))
                    result = object_value(
                        session.request(Method.CRAFT_FETCH, {"craft_uri": str(uri)}),
                        {"craft"},
                    )
                    craft = object_value(result["craft"], {"revision", "index", "index_digest"}, {"browser_url"})
                    if craft["index_digest"] != expected:
                        self._reject(
                            HTTPStatus.CONFLICT, "Index changed. Fetch its digest again.", "PreconditionFailed"
                        )
                        return
                    files = RpcAssetRetrieval(session, download=download.callback)
                    live = decode_fetch(
                        result,
                        uri,
                        files.fetch_asset,
                        read_files=files.fetch_assets if download.configured else None,
                    )
                    actor = self._identity(uri.store)
                    if actor is None:
                        raise ValueError("The backend did not identify a write actor for this store")
                    prepared = build_live_update(live, str(actor))
                except OperationError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, inspector_error(download.explain(exc)))
                    return
                except (CspError, ValueError, TypeError, RecursionError) as exc:
                    self._reject(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._json(HTTPStatus.OK, prepared)
                return
            if self.path == "/api/prepare":
                try:
                    prepared = prepare_files(request)
                except (CspError, ValueError, RecursionError) as exc:
                    self._reject(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                self._json(HTTPStatus.OK, prepared)
                return
            if not isinstance(request, dict) or set(request) not in (
                {"method", "params"},
                {"method", "params", "confirm"},
            ):
                self._reject(HTTPStatus.BAD_REQUEST, "method and params required")
                return
            method, params = request["method"], request["params"]
            if not isinstance(method, str) or method not in methods:
                self._reject(HTTPStatus.BAD_REQUEST, "method not advertised by backend")
                return
            batch = isinstance(params, list)
            if not isinstance(params, dict) and not (
                batch and params and all(isinstance(item, dict) for item in params)
            ):
                self._reject(HTTPStatus.BAD_REQUEST, "params must be an object or a nonempty array of objects")
                return
            mutation = method not in READ_METHODS
            if batch and mutation:
                self._reject(HTTPStatus.FORBIDDEN, "batch inspection is read only")
                return
            if mutation and request.get("confirm") is not True:
                self._reject(HTTPStatus.FORBIDDEN, "write confirmation required")
                return
            capture = self.path == "/api/exchange"
            streaming = capture and self.headers.get("Accept") == "application/x-ndjson"
            if streaming:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()

            def emit(value: dict[str, object]) -> None:
                # Finish reading the backend even if the browser disconnects.
                with suppress(OSError):
                    self.wfile.write(json.dumps(value).encode("utf-8") + b"\n")
                    self.wfile.flush()

            exchange: dict[str, object] = {}

            def on_sent(raw: bytes) -> None:
                exchange["request"] = raw.decode("utf-8")
                if streaming:
                    emit(exchange)

            try:
                result = (
                    session.request_batch_raw(method, params, on_sent=on_sent if capture else None)
                    if isinstance(params, list)
                    else session.request_raw(method, params, on_sent=on_sent if capture else None)
                )
            except OperationError as exc:
                if streaming:
                    emit(inspector_error(exc))
                else:
                    self._json(HTTPStatus.BAD_GATEWAY, {**exchange, **inspector_error(exc)})
                return
            if streaming:
                emit({"response": result.decode("utf-8")})
            elif capture:
                self._json(HTTPStatus.OK, {**exchange, "response": result.decode("utf-8")})
            else:
                self._respond(HTTPStatus.OK, result)

    return Handler
