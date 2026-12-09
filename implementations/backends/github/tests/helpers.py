"""Fresh revision inputs and isolated in-memory backend builders."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import yaml
from csp_sdk.backend import Backend, BackendOperations
from csp_sdk.client import Client
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, RevisionFiles

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub

BackendSetup = tuple[FakeGitHub, Backend]
ConsumerSetup = tuple[FakeGitHub, Backend, BackendOperations | Client]

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OTHER_ID = "craft_48m7ma64yc8zsag09zsd2xr2gf"
STAMP = "2026-10-16T12:00:00.000Z"
STORE = StoreUri("csp+https://github.com/alice/store")
URI = CraftUri(STORE, ID)
ACTOR = "github.com/alice"


def store_tree(api: FakeGitHub, name: str = "alice/store") -> dict[str, dict]:
    """Expose the current simulated Git tree for deliberate storage faults."""
    head = api.repos[name]["head"]
    return api.trees[api.commits[head]["tree"]["sha"]]


def revision_files(
    name: str = "retry-helper",
    identity: str = ID,
    prior: RevisionFiles | None = None,
    extra: File | None = None,
    evidence: list[dict] | None = None,
) -> RevisionFiles:
    """Build fresh revision bytes with independently calculated manifest hashes."""
    provenance = [
        {
            "action": "created",
            "at": STAMP,
            "by": ACTOR,
            "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
        }
    ]
    if prior:
        header, _, _ = split_craft_document(prior.get("CRAFT.md").content)
        provenance = deepcopy(yaml.safe_load(header)["provenance"])
        provenance.append(
            {
                "action": "revised",
                "at": STAMP,
                "by": ACTOR,
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
                "parent": "sha256:" + hashlib.sha256(prior.get("craft_manifest.json").content).hexdigest(),
            }
        )
    data = {
        "csp_spec": "0.19.0",
        "id": identity,
        "name": name,
        "description": "Bound retries",
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient failures"],
        "provenance": provenance,
    }
    if evidence is not None:
        data["evidence"] = evidence
    files = [File("CRAFT.md", encode_craft_document(data, "Use a bound.\n"))]
    if extra:
        files.append(extra)
    manifest = {
        "csp_spec": "0.19.0",
        "craft_document": {
            "sha256": hashlib.sha256(files[0].content).hexdigest(),
            "size": len(files[0].content),
        },
    }
    if extra:
        manifest["assets"] = {
            extra.path: {
                "sha256": hashlib.sha256(extra.content).hexdigest(),
                "size": len(extra.content),
                "executable": extra.executable,
                "media_type": "text/markdown",
            }
        }
    files.append(File("craft_manifest.json", canonical_json(manifest)))
    return RevisionFiles(tuple(files))


def seed(api: FakeGitHub, name: str = "alice/store", *, public: bool = False) -> None:
    """Create an empty authoritative store in the Git object simulator."""
    metadata = {
        "csp_spec": "0.19.0",
        "uri": "csp+https://github.com/" + name,
        "name": "store",
        "description": "Testing",
        "guidelines": "Reviewed craft content",
        "tags": [],
        "curator": {"uri": ACTOR},
    }
    api.seed(
        name,
        {
            ".csp_store/csp_store.json": json.dumps(metadata).encode(),
            ".csp_store/README.md": b'---\ncsp_spec: "0.19.0"\n---\n[CSP specification](https://craftsharingprotocol.org/)\n',
        },
        "public" if public else "private",
    )


def make_backend(cache_dir: Path | None = None, *, file_link_min_size: int = 1) -> BackendSetup:
    """Compose a production backend over isolated, simulated GitHub storage."""
    api = FakeGitHub()
    seed(api)
    backend = BackendFactory(file_link_min_size=file_link_min_size).github(
        hosts=("github.com",), apis={"github.com": api}, cache_dir=cache_dir, cache_enabled=cache_dir is not None
    )
    return api, backend


def capability(target: BackendOperations | Client, name: str) -> object:
    """Select direct operations or a verified client's concern for shared contracts."""
    if isinstance(target, BackendOperations):
        return target
    fields = {
        "publish": "publisher",
        "update": "updater",
        "deprecate": "deprecator",
        "revoke": "revoker",
        "search": "search",
    }
    concern = getattr(target, fields[name])
    assert concern is not None
    return concern


class MemoryBytes:
    """Isolate byte-cache contracts from any concrete filesystem layout."""

    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        """Return an exact stored value or a miss."""
        return self.values.get(key)

    def put(self, key: str, data: bytes) -> None:
        """Keep exact bytes for a cache-tier test."""
        self.values[key] = data

    def delete(self, key: str) -> None:
        """Discard one key from the backing tier."""
        self.values.pop(key, None)
