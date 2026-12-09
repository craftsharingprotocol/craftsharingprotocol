"""Native Craft documents cross storage and lifecycle boundaries unchanged."""

import pytest
import yaml
from csp_sdk.backend import LifecycleChange, SearchQuery, SearchRequest
from csp_sdk.errors import NotFoundError, OperationError
from csp_sdk.model.craft_document import encode_craft_document, split_craft_document
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File, RevisionFiles, build_revision
from csp_sdk.testing import check_rpc_reads
from helpers import ID, OTHER_ID, STORE, URI, BackendSetup, revision_files, store_tree


def native_files() -> RevisionFiles:
    """Build a native entrypoint with supporting text and an opaque skill attachment."""
    header, _, _ = split_craft_document(revision_files().get("CRAFT.md").content)
    metadata = yaml.safe_load(header)
    metadata["related_crafts"] = [
        {"uri": "csp+https://github.com/unavailable/related-store#craft_48m7ma64yc8zsag09zsd2xr2gf"}
    ]
    raw = encode_craft_document(metadata, "Use bounded retries.\n")
    files = RevisionFiles(
        (
            File("CRAFT.md", raw),
            File("references/details.md", b"Read Retry-After."),
            File("skills/helper.skill", b"\x00\xff"),
        )
    )
    return build_revision(
        files,
        media_types={
            "CRAFT.md": "text/markdown",
            "references/details.md": "text/markdown",
            "skills/helper.skill": "application/octet-stream",
        },
    ).files


def test_publish_fetch_search_and_revoke_native_document(setup_backend: BackendSetup) -> None:
    """Publishing binds native bytes and revocation changes only the independent index."""
    _, backend = setup_backend
    files = native_files()
    published = backend.operations.publish(URI, files)
    fetched = backend.operations.fetch(URI)
    assert {file.path: file for file in fetched.files.files} == {
        file.path: file for file in files.files if file.path in {"CRAFT.md", "craft_manifest.json"}
    }
    check_rpc_reads(backend, URI, CraftUri(STORE, OTHER_ID))
    result = backend.operations.search(
        SearchRequest(stores=(STORE,), query=SearchQuery("bounded retries"), target="content")
    )
    assert result.hits[0].matches[0].path == "CRAFT.md"
    result = backend.operations.search(
        SearchRequest(stores=(STORE,), query=SearchQuery("Retry-After"), target="content")
    )
    assert result.hits[0].matches[0].path == "references/details.md"
    pinned = CraftUri(STORE, ID, published.revision)
    backend.operations.revoke(pinned, LifecycleChange("Unsafe"), published.index.digest)
    assert backend.operations.fetch_file(pinned, "CRAFT.md").content == files.get("CRAFT.md").content
    assert backend.operations.search(SearchRequest(stores=(STORE,))).hits == ()


def test_native_storage_fault_identifies_metadata(setup_backend: BackendSetup, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing native entrypoints carry the metadata resource kind through GitHub reads."""
    api, backend = setup_backend
    published = backend.operations.publish(URI, native_files())
    prefix = f".csp_store/crafts/{ID}/revisions/{published.revision[7:]}/"
    path = prefix + "CRAFT.md"
    tree = store_tree(api)
    missing = "repos/alice/store/git/blobs/" + tree[path]["sha"]
    original = api.request

    def request(endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        if endpoint == missing:
            raise NotFoundError("missing metadata blob")
        result = original(endpoint, method, body)
        if endpoint == "graphql":
            info = result["data"]["repository"]
            target = info.get("object") or info["defaultBranchRef"]["target"]
            for key, item in target.items():
                if key.startswith("f") and isinstance(item, dict) and item.get("object"):
                    item["object"]["isTruncated"] = True
        return result

    monkeypatch.setattr(api, "request", request)
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(URI)
    assert error.value.details.resource.kind == "craft_metadata"
