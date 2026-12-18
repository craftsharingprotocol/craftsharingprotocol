"""Serve the production GitHub backend against isolated storage for CLI tests."""

import json
import sys
from dataclasses import replace
from pathlib import Path

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub
from csp_sdk.backend import StaticBackend
from csp_sdk.errors import BackendDetail, PermissionDeniedError, UnavailableError
from csp_sdk.server import serve_streams

api = FakeGitHub()
metadata = {
    "csp_spec": "0.19.0",
    "uri": "csp+https://github.com/alice/store",
    "name": "store",
    "description": "Testing",
    "guidelines": "Reviewed content only",
    "tags": [],
    "curator": {"uri": "github.com/alice"},
}
if sys.argv[2] == "invalid-metadata":
    metadata.pop("name")
elif sys.argv[2] == "mismatched-metadata":
    metadata["uri"] = "csp+https://github.com/alice/other"
api.seed("alice/store", {".csp_store/csp_store.json": json.dumps(metadata).encode()})
api.repos["alice/store"]["settings"] = {
    "has_pull_requests": False,
    "has_issues": False,
    "has_wiki": False,
    "has_projects": False,
    "has_discussions": False,
    "allow_forking": True,
}
api.search_stores = ["alice/store"]
api.uncertain = sys.argv[2] == "uncertain"
if sys.argv[2] in {"settings-mismatch", "final-settings-mismatch"}:
    request = api.request

    def mismatched_settings(path, method="GET", body=None):
        result = request(path, method, body)
        if path == "repos/alice/new-store" and method == "GET":
            initialized = ".csp_store/csp_store.json" in api.files("alice/new-store")
            if initialized == (sys.argv[2] == "final-settings-mismatch"):
                result.pop("has_pull_requests", None)
                result["has_issues"] = True
                result["has_wiki"] = "unexpected upstream value"
        return result

    api.request = mismatched_settings
elif sys.argv[2] == "create-unavailable":
    request = api.request

    def unavailable_settings(path, method="GET", body=None):
        if path == "repos/alice/new-store" and method == "PATCH":
            raise UnavailableError(
                "private upstream message",
                retry_after=30,
                backend=BackendDetail(namespace="github", reason="http_error", metadata={"status": 503}),
            )
        return request(path, method, body)

    api.request = unavailable_settings

backend = BackendFactory().github(apis={"github.com": api}, cache_enabled=False)
if sys.argv[2] == "read-only":
    backend = StaticBackend(
        operations=replace(backend.operations, create_store=None, update_store=None, search_stores=None),
        addressing=backend.addressing,
    )
elif sys.argv[2] in {"unavailable", "permission"}:

    def fail_resolve(store):
        if sys.argv[2] == "permission":
            raise PermissionDeniedError("store access denied")
        raise UnavailableError("store unavailable")

    backend = StaticBackend(operations=replace(backend.operations, resolve=fail_resolve), addressing=backend.addressing)


class RecordingOutput:
    def write(self, raw: bytes) -> int:
        response = json.loads(raw)
        if sys.argv[2] == "incompatible" and "info" in response.get("result", {}):
            response["result"]["info"]["version"] = "99.0.0"
            raw = json.dumps(response).encode() + b"\n"
        if sys.argv[2] == "empty-ack" and set(response.get("result", {}).get("store", {})) == {"metadata_digest"}:
            response["result"] = {}
            raw = json.dumps(response).encode() + b"\n"
        state = {
            "response": response,
            "calls": api.calls,
            "repositories": sorted(api.repos),
            "metadata": {
                name: api.files(name)[".csp_store/csp_store.json"].decode()
                for name in api.repos
                if ".csp_store/csp_store.json" in api.files(name)
            },
        }
        with Path(sys.argv[1]).open("a") as capture:
            capture.write(json.dumps(state) + "\n")
        return sys.stdout.buffer.write(raw)

    def flush(self) -> None:
        sys.stdout.buffer.flush()


serve_streams(backend, sys.stdin.buffer, RecordingOutput())
