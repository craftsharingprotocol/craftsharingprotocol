"""Production GitHub backend over SDK stdio with isolated simulated storage."""

import base64
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub
from csp_sdk.backend import LifecycleChange, StaticBackend
from csp_sdk.errors import PermissionDeniedError
from csp_sdk.model.craft_document import encode_craft_document
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from csp_sdk.server import serve_streams

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
STORE = "csp+https://github.com/alice/store"
URI = CraftUri.parse(f"{STORE}#{ID}")
ACTOR = "github.com/alice"


def revision(*, revised=False):
    metadata = {
        "csp_spec": "0.19.0",
        "id": ID,
        "name": "retry-helper",
        "description": "Bound retries",
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient failures"],
        "provenance": [
            {
                "action": "created",
                "at": "2026-09-21T13:07:00.000Z",
                "by": ACTOR,
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
            }
        ],
    }
    body = "Retry carefully.\n"
    if revised:
        metadata["provenance"].append(
            {
                "action": "revised",
                "at": "2026-09-22T13:07:00.000Z",
                "by": ACTOR,
                "parent": revision().digest,
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
            }
        )
        body = "Retry carefully, at most three times.\n"
    files = RevisionFiles(
        (
            File("CRAFT.md", encode_craft_document(metadata, body)),
            File("scripts/retry.sh", b"#!/bin/sh\nexit 0\n", True),
        )
    )
    return build_revision(files, media_types={"CRAFT.md": "text/markdown", "scripts/retry.sh": "text/x-sh"})


def seed(backend, operation):
    """Publish the deterministic starting state that each scripted operation acts on."""
    with patch("csp_backend_github.factory.datetime") as clock:
        clock.now.return_value = datetime(2026, 11, 3, tzinfo=UTC)
        result = backend.operations.publish(URI, revision().files)
        if operation == "delete_revision":
            result = backend.operations.update(URI, revision(revised=True).files, result.index.digest)
        if operation in ("undeprecate", "unrevoke"):
            change = LifecycleChange("Awaiting review")
            if operation == "undeprecate":
                result = backend.operations.deprecate(URI, change, result.index.digest)
            else:
                pinned = replace(URI, digest=result.index.default_revision_digest)
                result = backend.operations.revoke(pinned, change, result.index.digest)
    return result.index


def main():
    capture, operation, mode = sys.argv[1:]
    api = FakeGitHub()
    metadata = {
        "csp_spec": "0.19.0",
        "uri": STORE,
        "name": "store",
        "description": "Testing",
        "guidelines": "Reviewed content",
        "tags": [],
        "curator": {"uri": ACTOR},
    }
    api.seed("alice/store", {".csp_store/csp_store.json": json.dumps(metadata).encode()})
    backend = BackendFactory().github(apis={"github.com": api}, cache_enabled=False)
    if operation != "publish":
        seed(backend, operation)
    if operation == "fetch" and mode in ("invalid-store", "tampered-file"):
        stored = api.files("alice/store")
        if mode == "invalid-store":
            stored[".csp_store/csp_store.json"] = b"{}"
        else:
            path = next(path for path in stored if path.endswith("/scripts/retry.sh"))
            stored[path] = b"tampered supporting file\n"
        api.seed("alice/store", stored)
    api.calls.clear()
    api.uncertain = mode == "uncertain"
    if mode in ("read-only", "permission"):

        def denied(*args, **kwargs):
            raise PermissionDeniedError("publication is not writable")

        backend = StaticBackend(
            operations=replace(
                backend.operations,
                **{operation: None if mode == "read-only" else denied},
                **({"fetch_content": denied} if operation == "fetch" and mode == "permission" else {}),
            ),
            addressing=backend.addressing,
        )

    class RecordingInput:
        request = None

        def readline(self, size=-1):
            raw = sys.stdin.buffer.readline(size)
            if raw:
                self.request = json.loads(raw)
            return raw

    incoming = RecordingInput()

    class RecordingOutput:
        def write(self, raw):
            response = json.loads(raw)
            request = incoming.request
            if (
                mode == "empty-ack"
                and request.get("method")
                == {
                    "publish": "crafts/publish",
                    "update": "crafts/update",
                    "deprecate": "crafts/deprecate",
                    "revoke": "crafts/revisions/revoke",
                    "delete": "crafts/delete",
                    "delete_revision": "crafts/revisions/delete",
                }[operation]
            ):
                response["result"] = {}
                raw = json.dumps(response).encode() + b"\n"
            snapshot = {
                "request": request,
                "response": response,
                "calls": api.calls,
                "files": {
                    path: base64.b64encode(content).decode() for path, content in api.files("alice/store").items()
                },
            }
            with Path(capture).open("a") as output:
                output.write(json.dumps(snapshot) + "\n")
            return sys.stdout.buffer.write(raw)

        def flush(self):
            sys.stdout.buffer.flush()

    serve_streams(backend, incoming, RecordingOutput())


if __name__ == "__main__":
    main()
