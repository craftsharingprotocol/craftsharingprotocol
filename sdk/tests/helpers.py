"""Independent document and bundle builders for adversarial SDK tests."""

import base64
import hashlib
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml

from csp_sdk.backend import (
    FetchResult,
    ResolveResult,
    SearchQuery,
    SearchRequest,
    SearchResult,
    StaticBackend,
    StoreAudience,
    UriPrefixAddressing,
)
from csp_sdk.client import StdioRegistration
from csp_sdk.errors import InvalidStoredDataError, NotFoundError, OperationError, PermissionDeniedError
from csp_sdk.model import encode_index
from csp_sdk.model.catalog import SearchEntry, parse_summary
from csp_sdk.model.craft_document import encode_craft_document
from csp_sdk.model.documents import canonical_json, dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, RevisionFiles, VerifiedRevision, catalog_entry, verify_revision
from csp_sdk.toolbox.file_store import FileStoreReader
from csp_sdk.toolbox.literal_search import LiteralSearch

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OTHER_ID = "craft_00000000008008000000000000"
STAMP = "2026-09-21T13:07:00.000Z"


BackendStub = StaticBackend


def valid_metadata() -> dict[str, Any]:
    """Build a minimal valid metadata document that each test can mutate independently."""
    return {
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


def build_revision(
    data: dict[str, Any] | None = None,
    extra: Iterable[File] = (),
    *,
    manifest_patch: Callable[[dict[str, Any]], None] | None = None,
    raw_metadata: bytes | None = None,
) -> tuple[RevisionFiles, str]:
    """Assemble independently hashed files with optional malformed content or manifest overrides."""
    data = valid_metadata() if data is None else data
    body = "Retry carefully.\n"
    document = (
        encode_craft_document(data, body)
        if raw_metadata is None
        else b"---\n" + raw_metadata + b"---\n" + body.encode()
    )
    files = [File("CRAFT.md", document), *extra]
    manifest: dict[str, Any] = {
        "csp_spec": "0.19.0",
        "craft_document": {"sha256": hashlib.sha256(document).hexdigest(), "size": len(document)},
    }
    if files[1:]:
        manifest["assets"] = {
            f.path: {
                "sha256": hashlib.sha256(f.content).hexdigest(),
                "size": len(f.content),
                "media_type": "text/markdown",
                "executable": f.executable,
            }
            for f in files[1:]
        }
    if manifest_patch:
        manifest_patch(manifest)
    raw = canonical_json(manifest)
    return RevisionFiles((*files, File("craft_manifest.json", raw))), "sha256:" + hashlib.sha256(raw).hexdigest()


STORE = StoreUri("csp+https://github.com/alice/store")
URI = CraftUri(STORE, ID)
LATER = "2026-09-22T13:07:00.000Z"


def response(
    store: StoreUri = STORE, stamp: str = STAMP, *, source: CraftUri | None = None, revoked: bool = False
) -> FetchResult:
    """Build a fresh backend response with independently selected publication state."""
    files, digest = build_revision()
    record = {"by": "github.com/publisher", "published_at": STAMP}
    if source:
        record["source"] = str(source)
    if revoked:
        record["revoked"] = {"at": stamp, "by": "github.com/publisher", "reason": "Unsafe"}
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": ID,
            "default_revision_digest": digest,
            "updated_at": stamp,
            "revisions": {digest: record},
        },
        store,
    )
    return FetchResult(CraftUri(store, ID), index, files)


def store_metadata(store: StoreUri = STORE) -> bytes:
    """Build the independently resolved store document for test fixtures."""
    return dump(
        {
            "csp_spec": "0.19.0",
            "uri": str(store),
            "name": "store",
            "description": "Testing",
            "guidelines": "Reviewed crafts",
            "tags": [],
            "curator": {"uri": "github.com/alice"},
        }
    )


def search_source(
    *files: File, manifest_patch: Callable[[dict], None] | None = None
) -> tuple[SearchEntry, VerifiedRevision]:
    """Bind catalog metadata to independently hashed revision files."""
    original = response()
    bundle, selected = build_revision(extra=files, manifest_patch=manifest_patch)
    revision = verify_revision(bundle, selected)
    data = original.index.document()
    data["revisions"] = {selected: data["revisions"][data["default_revision_digest"]]}
    data["default_revision_digest"] = selected
    index = encode_index(data, STORE)
    return parse_summary(dump(catalog_entry(str(STORE), index, revision))), revision


def search_result() -> SearchResult:
    """Create literal evidence tied to a hashed source revision."""
    entry, revision = search_source(File("references/reference.txt", b"before\nRetry-After\nafter"))
    hit, _ = LiteralSearch(SearchRequest(query=SearchQuery("retry-after"), target="all")).scan(entry, revision)
    assert hit is not None
    return SearchResult((hit,))


def fetch_projection(result: FetchResult) -> dict:
    """Build a fetch projection independently from the fixture's original documents."""
    metadata = yaml.safe_load(result.files.get("CRAFT.md").content.decode().split("---", 2)[1])
    manifest = json.loads(result.files.get("craft_manifest.json").content)
    body = re.split(r"(?m)^---\r?\n", result.files.get("CRAFT.md").content.decode("utf-8"), maxsplit=2)[2]
    return {
        "craft": {
            "revision": {
                "digest": result.uri.digest or result.index.default_revision_digest,
                "manifest": manifest,
                "metadata": metadata,
                "content": {"text": body},
            },
            "index": result.index.document(),
            "index_digest": result.index.digest,
        },
    }


def file_responses(files: RevisionFiles) -> dict[str, dict]:
    """Expose the original fixture bytes through independent per-path envelopes."""
    return {
        file.path: {"asset": {"size": len(file.content), "base64": base64.b64encode(file.content).decode()}}
        for file in files.files
    }


RPC_STORE = StoreUri("csp+demo://example/store")
RPC_URI = CraftUri(RPC_STORE, ID)
RPC_METADATA = dump(
    {
        "csp_spec": "0.19.0",
        "uri": str(RPC_STORE),
        "name": "example",
        "description": "An example store",
        "guidelines": "Use verified revisions",
        "tags": [],
        "curator": {"uri": "example.com/alice"},
    }
)


class RpcRetrieval:
    """Serve a fixed store with fresh revision data for RPC tests."""

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Return the fixture revision with the requested address."""
        if uri.store != RPC_STORE:
            raise NotFoundError("private diagnostic")
        files, digest = build_revision()
        index = encode_index(
            {
                "csp_spec": "0.19.0",
                "id": ID,
                "default_revision_digest": digest,
                "updated_at": STAMP,
                "revisions": {digest: {"published_at": STAMP, "by": "example.com/alice"}},
            },
            RPC_STORE,
        )
        return FetchResult(uri, index, files)


class RpcResolution:
    """Resolve the RPC fixture store with a stable conditional token."""

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Return the complete fixture store summary."""
        if store != RPC_STORE:
            raise PermissionDeniedError("private diagnostic")
        return ResolveResult(RPC_METADATA, StoreAudience(scope="personal"))


PEER = r"""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
sys.stdout.reconfigure(newline="\n")
mode, log = sys.argv[1:]
Path(log + ".pid").write_text(str(os.getpid()))
if mode == "unread": time.sleep(30)
for line in sys.stdin:
    request = json.loads(line)
    with Path(log + ".frames.jsonl").open("a") as stream:
        stream.write(line)
    if isinstance(request, list):
        assert mode.startswith("fixture:")
        fixtures = json.loads(Path(mode[8:]).read_text())
        replies = []
        for item in request:
            with Path(log).open("a") as stream:
                stream.write(item["method"] + "\n")
            with Path(log + ".jsonl").open("a") as stream:
                stream.write(json.dumps(item) + "\n")
            result = fixtures[item["method"]][item["params"]["path"]]
            replies.append({"jsonrpc": "2.0", "id": item["id"], "result": result})
        encoded = json.dumps(list(reversed(replies)))
        with Path(log + ".responses.jsonl").open("a") as stream:
            stream.write(encoded + "\n")
        print(encoded, flush=True)
        continue
    with Path(log).open("a") as stream:
        stream.write(request["method"] + "\n")
    with Path(log + ".jsonl").open("a") as stream:
        stream.write(json.dumps(request) + "\n")
    if request["method"] == "rpc.discover":
        names = ["stores/resolve", "crafts/fetch", "crafts/assets/fetch"]
        if mode == "partial": names.append("crafts/publish")
        if mode.startswith("fixture:"):
            names += ["crafts/publish", "crafts/update", "crafts/deprecate", "crafts/revisions/revoke"]
            if "stores/search" in json.loads(Path(mode[8:]).read_text()): names.append("stores/search")
        if mode == "missing": names.remove("stores/resolve")
        version = "0.20.0" if mode == "version" else "0.19.0"
        result = {"openrpc": "1.4.1", "info": {"title": "Peer", "version": version},
                  "methods": [{"name": name} for name in names]}
        if mode.startswith("fixture:") and "x-csp-limits" in json.loads(Path(mode[8:]).read_text()):
            result["x-csp-limits"] = json.loads(Path(mode[8:]).read_text())["x-csp-limits"]
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
        continue
    if mode.startswith("fixture:"):
        fixtures = json.loads(Path(mode[8:]).read_text())
        if request["method"] == "stores/resolve" and "stores/resolve" not in fixtures:
            metadata = {
                "uri": request["params"]["store_uri"],
                "name": "example",
                "description": "Fixture store",
                "guidelines": "Use verified revisions",
                "tags": [],
                "curator": {"uri": "example.com/alice"},
            }
            raw = json.dumps(metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
            result = {"store": {"metadata": metadata, "metadata_digest": "sha256:" + hashlib.sha256(raw).hexdigest()}}
        else:
            result = fixtures[request["method"]]
        if request["method"] == "crafts/assets/fetch": result = result[request["params"]["path"]]
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
        continue
    if mode == "timeout": time.sleep(30)
    if mode == "eof": break
    if mode == "stderr": sys.stderr.write("diagnostic\n" * 10000)
    responses = {
        "invalid-json": b"hello\n",
        "crlf": b'{"jsonrpc":"2.0","id":1,"result":{}}\r\n',
        "bad-id": b'{"jsonrpc":"2.0","id":999,"result":null}\n',
        "boolean-id": b'{"jsonrpc":"2.0","id":true,"result":null}\n',
        "unterminated": b'{"jsonrpc":"2.0","id":1,"result":null}',
        "utf8": b'\xff\n',
        "duplicate": b'{"jsonrpc":"2.0","id":1,"id":1,"result":null}\n',
        "both": b'{"jsonrpc":"2.0","id":1,"result":null,"error":{}}\n',
        "constant": b'{"jsonrpc":"2.0","id":1,"result":NaN}\n',
        "nested": b'{"jsonrpc":"2.0","id":1,"result":' + b'[' * 2000 + b']' * 2000 + b'}\n',
        "oversize": b'x' * 2048 + b'\n',
        "unknown-error": b'{"jsonrpc":"2.0","id":1,"error":{"code":-32603,"message":"internal"}}\n',
        "known-error": b'{"jsonrpc":"2.0","id":1,"error":{"code":1003,"message":"denied"}}\n',
        "invalid-params": b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"invalid params"}}\n',
        "invalid-request": b'{"jsonrpc":"2.0","id":1,"error":{"code":-32600,"message":"invalid request"}}\n',
        "missing-method": b'{"jsonrpc":"2.0","id":1,"error":{"code":-32601,"message":"missing method"}}\n',
    }
    if mode in responses:
        sys.stdout.buffer.write(responses[mode])
        sys.stdout.buffer.flush()
        if mode == "unterminated": break
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": request["params"]}), flush=True)
"""


def registration(tmp_path: Path, mode: str) -> StdioRegistration:
    """Start an independent peer and record received requests and its process ID."""
    return StdioRegistration(
        addressing=UriPrefixAddressing("csp+demo://"),
        command=(sys.executable, "-c", PEER, mode, str(tmp_path / "requests")),
    )


def assert_reaped(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """Verify the exact child process observed by the peer has exited and been reaped."""
    process_id = int((tmp_path / "requests.pid").read_text())
    assert any(process.pid == process_id and process.returncode is not None for process in children)


def assert_peer_started(tmp_path: Path, children: list[subprocess.Popen[bytes]]) -> None:
    """Separate peer startup from the request deadline exercised by timeout tests."""
    deadline = time.monotonic() + 10
    while not (tmp_path / "requests.pid").exists():
        assert children[-1].poll() is None, "stdio peer exited before startup"
        assert time.monotonic() < deadline, "stdio peer did not finish startup within 10 seconds"
        time.sleep(0.01)


class MemoryFileSnapshot:
    """Serve a copied file tree with observable bounded reads and no host dependencies."""

    def __init__(self, files: dict[str, File]) -> None:
        self.files = dict(files)
        self.entries: dict[str, Literal["file", "directory"]] = dict.fromkeys(files, "file")
        for path in files:
            parts = path.split("/")
            for depth in range(1, len(parts)):
                self.entries["/".join(parts[:depth])] = "directory"
        self.reads: list[tuple[str, int, int | None]] = []

    def read(self, path: str, maximum: int, expected_size: int | None = None) -> File:
        """Enforce size bounds before returning files from this fixed snapshot."""
        self.reads.append((path, maximum, expected_size))
        if path not in self.files:
            raise InvalidStoredDataError("required store file missing")
        file = self.files[path]
        size = len(file.content)
        if size > maximum or (expected_size is not None and size != expected_size):
            raise InvalidDataError(path, "oversized or incorrectly sized file")
        return file

    def reader(self) -> FileStoreReader:
        """Bind the SDK reader to the fixture store and this snapshot."""
        return FileStoreReader(RPC_STORE, lambda: self.entries, self.read)


def file_store_snapshot() -> tuple[MemoryFileSnapshot, FetchResult]:
    """Build the file representation from independently hashed revision bytes."""
    result = response(RPC_STORE)
    root = ".csp_store/"
    prefix = f"{root}crafts/{ID}/revisions/{result.index.default_revision_digest.removeprefix('sha256:')}/"
    files = {
        root + "csp_store.json": File(root + "csp_store.json", store_metadata(result.uri.store)),
        root + "README.md": File(
            root + "README.md", b'---\ncsp_spec: "0.19.0"\n---\nhttps://craftsharingprotocol.org/\n'
        ),
        root + f"crafts/{ID}/craft_index.json": File(root + f"crafts/{ID}/craft_index.json", result.index.raw),
    }
    for file in result.files.files:
        files[prefix + file.path] = File(prefix + file.path, file.content, file.executable)
    return MemoryFileSnapshot(files), result


@contextmanager
def raises_cause(match: str) -> Iterator[pytest.ExceptionInfo[OperationError]]:
    """Expect an operation error whose located cause, or else its message, matches."""
    with pytest.raises(OperationError) as error:
        yield error
    assert re.search(match, str(error.value.__cause__ or error.value)), str(error.value.__cause__ or error.value)
