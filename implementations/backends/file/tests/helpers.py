"""Independent on-disk store fixtures and manifest builders."""

import hashlib
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml
from csp_sdk.errors import OperationError
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File, RevisionFiles

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OTHER_ID = "craft_48m7ma64yc8zsag09zsd2xr2gf"
STAMP = "2026-10-16T12:00:00.000Z"
USER_URI = "example.com/alice"


def metadata(files: RevisionFiles) -> dict:
    """Read the fixture's YAML frontmatter independently of SDK validation."""
    return yaml.safe_load(split_craft_document(files.get("CRAFT.md").content)[0])


def bundle(
    name: str = "retry-helper",
    identity: str = ID,
    prior: RevisionFiles | None = None,
    *,
    body: str = "Use a bound.\n",
    payload: bytes | None = None,
) -> RevisionFiles:
    """Construct a complete bundle with hashes computed independently of the SDK."""
    event = {
        "action": "created",
        "at": STAMP,
        "by": USER_URI,
        "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
    }
    provenance = [event]
    if prior:
        provenance = metadata(prior)["provenance"]
        provenance.append({**event, "action": "revised", "parent": selected(prior)})
    data = {
        "csp_spec": "0.19.0",
        "id": identity,
        "name": name,
        "description": "Bound retries",
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient failures"],
        "tags": ["retry"],
        "provenance": provenance,
    }
    files = [
        File("CRAFT.md", encode_craft_document(data, f"# {name}\n\n{body}")),
        File("references/notes.md", b"Related notes.\n"),
        File("scripts/run.sh", b"#!/bin/sh\nexit 0\n", executable=True),
    ]
    if payload is not None:
        files.append(File("assets/payload.bin", payload))
    manifest = {
        "csp_spec": "0.19.0",
        "craft_document": {
            "sha256": hashlib.sha256(files[0].content).hexdigest(),
            "size": len(files[0].content),
        },
        "assets": {
            file.path: {
                "sha256": hashlib.sha256(file.content).hexdigest(),
                "size": len(file.content),
                "executable": file.executable,
                "media_type": (
                    "application/octet-stream"
                    if file.path.endswith(".bin")
                    else "text/plain"
                    if file.path.endswith(".sh")
                    else "text/markdown"
                ),
            }
            for file in files[1:]
        },
    }
    return RevisionFiles((*files, File("craft_manifest.json", canonical_json(manifest))))


def selected(files: RevisionFiles) -> str:
    """Hash original manifest bytes without invoking the implementation's digest helper."""
    return "sha256:" + hashlib.sha256(files.get("craft_manifest.json").content).hexdigest()


def seed(root: Path, files: RevisionFiles | None = None) -> StoreUri:
    """Create standard store files directly, independent of backend publication."""
    root.mkdir(parents=True, exist_ok=True)
    store = StoreUri("csp+" + root.resolve().as_uri())
    directory = root / ".csp_store"
    directory.mkdir(mode=0o700)
    metadata = {
        "csp_spec": "0.19.0",
        "uri": str(store),
        "name": "store",
        "description": "Test store",
        "guidelines": "Reviewed content",
        "tags": [],
        "curator": {"uri": USER_URI},
    }
    (directory / "csp_store.json").write_text(json.dumps(metadata))
    (directory / "README.md").write_text(
        '---\ncsp_spec: "0.19.0"\n---\n[CSP specification](https://craftsharingprotocol.org/)\n'
    )
    if files:
        install(root, files)
    return store


def install(root: Path, files: RevisionFiles) -> Path:
    """Write a published revision and index and return its immutable directory."""
    data = metadata(files)
    digest = selected(files)
    craft = root / ".csp_store" / "crafts" / data["id"]
    revision = craft / "revisions" / digest.removeprefix("sha256:")
    for file in files.files:
        path = revision / file.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(file.content)
        path.chmod(0o750 if file.executable else 0o640)
    index = {
        "csp_spec": "0.19.0",
        "id": data["id"],
        "default_revision_digest": digest,
        "updated_at": STAMP,
        "revisions": {digest: {"published_at": STAMP, "by": USER_URI}},
    }
    (craft / "craft_index.json").write_text(json.dumps(index))
    return revision


def metadata_change(files: RevisionFiles, changes: dict) -> RevisionFiles:
    """Rehash deliberate metadata changes so tests reach semantic validation."""
    data = metadata(files)
    data.update(changes)
    _, body, _ = split_craft_document(files.get("CRAFT.md").content)
    raw = encode_craft_document(data, body)
    manifest = json.loads(files.get("craft_manifest.json").content)
    manifest["craft_document"].update({"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    return RevisionFiles(
        tuple(
            File(file.path, raw)
            if file.path == "CRAFT.md"
            else File(file.path, canonical_json(manifest))
            if file.path == "craft_manifest.json"
            else file
            for file in files.files
        )
    )


@contextmanager
def raises_cause(match: str) -> Iterator[pytest.ExceptionInfo[OperationError]]:
    """Expect an operation error whose message or located cause matches."""
    with pytest.raises(OperationError) as error:
        yield error
    text = f"{error.value} {error.value.__cause__}"
    assert re.search(match, text), text
