"""Generate request examples and own their verified live snapshot."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from csp_sdk.backend import FetchResult
from csp_sdk.client.client import StoreResolverClient
from csp_sdk.client.stdio import RpcResolution, rpc_whoami
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, encode_craft_document, split_craft_document
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri, new_craft_id
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    build_revision,
    parse_manifest,
    verify_revision,
)
from csp_sdk.rpc.methods import READ_METHODS, Method
from csp_sdk.rpc.wire import MAX_MESSAGE_BYTES, decode_fetch, encode_publication, object_value

from csp_inspector.revisions import prepare_files

EXAMPLE_ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
EMPTY_DIGEST = "sha256:" + "0" * 64
NamedExamples = dict[str, dict[str, dict]]


def load_named_examples(path: Path) -> NamedExamples:
    """Read local request parameters grouped by method and menu label."""
    with path.open("rb") as source:
        examples = load(source.read(MAX_MESSAGE_BYTES + 1), path.name, limit=MAX_MESSAGE_BYTES)
    for method, entries in examples.items():
        if not method.strip() or not isinstance(entries, dict):
            raise ValueError("expected method names mapped to objects of named examples")
        for name, params in entries.items():
            if not name.strip() or not isinstance(params, dict):
                raise ValueError(f"expected nonempty example names mapped to parameter objects for {method}")
    # Require values that round-trip through the browser's JSON parser.
    dump(examples)
    return examples


def build_examples(
    methods: dict[str, tuple[str, ...]],
    example_craft: CraftUri | None = None,
    live: FetchResult | None = None,
    by: UserUri | None = None,
) -> dict[str, dict]:
    target = live.uri if live else example_craft
    store = str(target.store) if target else "<store_uri>"
    craft = str(target) if target else "<craft_uri>"
    index_digest = live.index.digest if live else EMPTY_DIGEST
    revision = live.index.default_revision_digest if live else EMPTY_DIGEST
    pinned = f"{craft}@{revision}" if target else "<pinned_craft_uri>"
    asset_path = (
        next(
            (
                file.path
                for file in live.files.files
                if file.path not in {CRAFT_DOCUMENT_FILENAME, CRAFT_MANIFEST_FILENAME}
            ),
            "<path>",
        )
        if live
        else "<path>"
    )
    values = {
        "store_uri": store,
        "store_uris": [store],
        "craft_uri": craft,
        "query": {"text": "example"},
        "path": "<path>",
    }
    actor = by or "example.com/alice"
    update_id = target.id if target else EXAMPLE_ID
    authored = [
        {
            "path": CRAFT_DOCUMENT_FILENAME,
            "text": f"""---
csp_spec: 0.19.0
id: {update_id}
name: hello-world
description: An example craft
kinds: [procedure]
applicability_contexts: [Demonstrating CSP publication]
provenance:
  - action: created
    at: '2026-10-21T00:00:00.000Z'
    by: {json.dumps(actor)}
    environment:
      csp.client.name: csp-inspector
      csp.client.version: 0.1.0
---
Say hello.
""",
        },
    ]
    publish_id = new_craft_id()
    store_metadata = {
        "name": "inspector-store",
        "description": "An example store",
        "guidelines": "Reviewed content only",
        "tags": [],
        "curator": {"uri": actor},
    }
    examples: dict[str, dict] = {
        Method.DISCOVER: {},
        Method.STORE_RESOLVE: {"store_uri": store},
        Method.STORE_SEARCH: {},
        Method.STORE_CREATE: {
            "store_uri": "<store_uri>",
            "metadata": store_metadata,
            "audience": {"scope": "personal"},
        },
        Method.STORE_UPDATE: {
            "store_uri": store,
            "metadata": {**store_metadata, "description": "Updated example store"},
            "expected_metadata_digest": EMPTY_DIGEST,
        },
        Method.WHOAMI: {"store_uri_prefix": store if target else "<store_uri_prefix>"},
        Method.CRAFT_SEARCH: {"store_uris": [store], "query": {"text": "example"}}
        if target
        else {"query": {"text": "example"}},
        Method.CRAFT_FETCH: {"craft_uri": craft},
        Method.CRAFT_ASSET_FETCH: {"craft_uri": pinned, "path": asset_path},
        Method.CRAFT_PUBLISH: {
            "craft_uri": f"{store}#{publish_id}",
            **prepare_files({"files": authored, "craft_id": publish_id}),
        },
        Method.CRAFT_UPDATE: build_live_update(live, actor)
        if live and by
        else {
            "craft_uri": craft,
            "expected_index_digest": EMPTY_DIGEST,
            **prepare_files({"files": authored}),
        },
        Method.CRAFT_DEPRECATE: {
            "craft_uri": craft,
            "expected_index_digest": index_digest,
            "reason": "Superseded by a newer skill",
        },
        Method.CRAFT_UNDEPRECATE: {
            "craft_uri": craft,
            "expected_index_digest": index_digest,
            "reason": "This craft is maintained again",
        },
        Method.REVISION_REVOKE: {
            "craft_uri": pinned,
            "expected_index_digest": index_digest,
            "reason": "This revision is unsafe to use",
        },
        Method.REVISION_UNREVOKE: {
            "craft_uri": pinned,
            "expected_index_digest": index_digest,
            "reason": "The revision passed re-review",
        },
        Method.CRAFT_DELETE: {
            "craft_uri": craft,
            "expected_index_digest": index_digest,
            "reason": "Published to the wrong store",
        },
        Method.REVISION_DELETE: {
            "craft_uri": pinned,
            "expected_index_digest": index_digest,
            "reason": "This revision exposed a credential",
        },
    }
    return {
        name: examples.get(
            name,
            {field: (values if name in READ_METHODS else {}).get(field, f"<{field}>") for field in fields},
        )
        for name, fields in methods.items()
    }


def build_live_update(live: FetchResult, actor: str) -> dict:
    verified = verify_revision(live.files, live.index.default_revision_digest)
    metadata = verified.metadata.document()
    metadata["provenance"].append(
        {
            "action": "revised",
            "at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "by": actor,
            "parent": live.index.default_revision_digest,
            "environment": {"csp.client.name": "csp-inspector", "csp.client.version": "0.1.0"},
        }
    )
    _, body, _ = split_craft_document(live.files.get(CRAFT_DOCUMENT_FILENAME).content)
    updated = File(CRAFT_DOCUMENT_FILENAME, encode_craft_document(metadata, body))
    manifest = parse_manifest(live.files.get(CRAFT_MANIFEST_FILENAME).content, verified.digest)
    files = RevisionFiles(
        tuple(
            updated if file.path == CRAFT_DOCUMENT_FILENAME else file
            for file in live.files.files
            if file.path != CRAFT_MANIFEST_FILENAME
        )
    )
    revised = build_revision(files, media_types={path: record.media_type for path, record in manifest.files.items()})
    return {
        "craft_uri": str(live.uri),
        "expected_index_digest": live.index.digest,
        **encode_publication(revised.files),
    }


class ExampleProvider:
    def __init__(
        self,
        session: StdioSession,
        methods: dict[str, tuple[str, ...]],
        retrieve: Callable[[CraftUri], FetchResult],
        example_craft: CraftUri | None,
    ) -> None:
        self.session = session
        self.methods = methods
        self.retrieve = retrieve
        self.example_craft = example_craft
        self.by: UserUri | None = None
        self.cached: FetchResult | None = None
        self.lock = Lock()
        self.store_resolver = StoreResolverClient(RpcResolution(session).resolve, session.registration.addressing)

    def get(self, *, refresh: bool = False) -> dict[str, dict]:
        with self.lock:
            if refresh and self.example_craft is not None:
                self.cached = self._refresh(self.example_craft)
                self.by = self._example_actor(self.cached.uri.store)
            live, actor = self.cached, self.by
        return build_examples(self.methods, self.example_craft, live, actor)

    def _example_actor(self, store: StoreUri) -> UserUri | None:
        if Method.WHOAMI not in self.methods or self.methods.keys() <= READ_METHODS:
            return None
        try:
            return rpc_whoami(self.session, str(store))
        except (CspError, OperationError):
            return None

    def _refresh(self, selected: CraftUri) -> FetchResult:
        address = replace(selected, store=self.store_resolver.canonical_store(selected.store))
        if self.cached is not None:
            snapshot = self.cached
            result = object_value(
                self.session.request(Method.CRAFT_FETCH, {"craft_uri": str(address)}),
                {"craft"},
            )
            craft = object_value(result["craft"], {"revision", "index", "index_digest"}, {"browser_url"})
            revision = object_value(craft["revision"], {"digest", "manifest", "metadata", "content"})
            if revision["digest"] == snapshot.index.default_revision_digest:
                return decode_fetch(
                    result,
                    address,
                    lambda _uri, path: snapshot.files.get(path),
                )
        return self.retrieve(address)
