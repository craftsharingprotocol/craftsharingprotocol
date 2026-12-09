"""Shared CLI integration inputs and fixtures."""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from csp_sdk.backend import BackendOperations, FetchResult, ResolveResult, StaticBackend, UriPrefixAddressing
from csp_sdk.client import StdioBackend
from csp_sdk.model import encode_index
from csp_sdk.model.craft_document import encode_craft_document
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles
from csp_sdk.rpc.discovery import LOCAL_LIMITS
from csp_sdk.rpc.dispatch import Dispatcher

from csp.clock import SystemClock
from csp.formats.servers import ServerDef
from csp.ops.verified_fetch import verified_fetch
from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
from csp.workspace.providers.scratch_fs import ScratchFileSystemProvider

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"


def scratch_beside(path: Path) -> ScratchFileSystemProvider:
    return ScratchFileSystemProvider(path.parent / ".scratch", SystemClock())


URI = CraftUri.parse(f"csp+https://github.com/alice/store#{ID}")


STAMP = "2026-09-21T13:07:00.000Z"


SCRIPT = "scripts/run.sh"


NOTES = "references/notes.md"


def connection(
    monkeypatch: pytest.MonkeyPatch,
    *,
    body: str = "Retry carefully.\n",
    missing_document=False,
    rpc_calls=None,
    preferences=None,
    deprecated=None,
    extra_metadata=None,
    extra_files=(),
    file_link=None,
    publisher="github.com/alice",
    default_publisher=None,
    source=None,
):
    """Serve independently hashed files without stubbing any SDK verifier."""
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
                "at": STAMP,
                "by": "github.com/alice",
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
            }
        ],
    }
    if preferences is not None:
        metadata["preferences"] = preferences
    metadata.update(extra_metadata or {})
    files = {
        "CRAFT.md": File("CRAFT.md", encode_craft_document(metadata, body)),
        SCRIPT: File(SCRIPT, b"#!/bin/sh\nexit 0\n", True),
        NOTES: File(NOTES, b"Supporting notes.\n"),
    }
    files.update((file.path, file) for file in extra_files)
    manifest = canonical_json(
        {
            "csp_spec": "0.19.0",
            "craft_document": {
                "sha256": hashlib.sha256(files["CRAFT.md"].content).hexdigest(),
                "size": len(files["CRAFT.md"].content),
            },
            "assets": {
                p: {
                    "sha256": hashlib.sha256(f.content).hexdigest(),
                    "size": len(f.content),
                    "executable": f.executable,
                    "media_type": "text/plain",
                }
                for p, f in files.items()
                if p != "CRAFT.md"
            },
        }
    )
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    default_digest = digest
    revisions = {digest: {"by": publisher, "published_at": STAMP}}
    if source is not None:
        revisions[digest]["source"] = source
    if default_publisher is not None:
        default_digest = "sha256:" + "f" * 64
        revisions[default_digest] = {"by": default_publisher, "published_at": STAMP}
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": ID,
            "default_revision_digest": default_digest,
            "updated_at": STAMP,
            "revisions": revisions,
            **({"deprecated": deprecated} if deprecated else {}),
        },
        URI.store,
    )
    files["craft_manifest.json"] = File("craft_manifest.json", manifest)
    calls = []

    def read(uri, path):
        assert uri.digest == digest
        calls.append(path)
        return files[path]

    controls = (
        (files["craft_manifest.json"],) if missing_document else (files["craft_manifest.json"], files["CRAFT.md"])
    )
    store_metadata = json.dumps(
        {
            "csp_spec": "0.19.0",
            "uri": str(URI.store),
            "name": "store",
            "description": "A test store",
            "guidelines": "Reviewed crafts",
            "tags": [],
            "curator": {"uri": "github.com/alice"},
        }
    ).encode()
    backend = StaticBackend(
        BackendOperations(
            fetch=lambda uri: FetchResult(uri, index, RevisionFiles(controls)),
            fetch_file=read,
            file_link=file_link,
            resolve=lambda store: ResolveResult(store_metadata),
        ),
        UriPrefixAddressing("csp+https://"),
    )
    if rpc_calls is not None:
        dispatcher = Dispatcher(backend)

        def request(method, params):
            rpc_calls.append((method, params))
            return dispatcher.call(method, params)

        session = SimpleNamespace(
            registration=SimpleNamespace(addressing=backend.addressing),
            limits=LOCAL_LIMITS,
            request=request,
            request_batch=lambda method, params: [request(method, item) for item in params],
            close=lambda: None,
        )

    @contextmanager
    def connect(*_args, download=None, **_kwargs):
        if rpc_calls is not None:
            yield StdioBackend(session, {"crafts/assets/fetch"}, download)
        else:
            yield SimpleNamespace(addressing=backend.addressing, operations=backend.operations, close=lambda: None)

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", connect)
    return files, digest, calls


def fetch(tmp_path: Path, *, requested=None):
    servers = {"gh": ServerDef(transport="stdio", uri_prefixes=["csp+https://"], command=["serve"])}
    return verified_fetch(
        servers,
        URI,
        state_root=tmp_path / "indices",
        fetched=FetchedFileSystemProvider(tmp_path / "fetched", scratch_beside(tmp_path / "fetched")),
        files=requested,
    )
