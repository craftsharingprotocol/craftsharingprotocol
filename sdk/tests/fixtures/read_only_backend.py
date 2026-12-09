#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["csp-sdk"]
# [tool.uv.sources]
# csp-sdk = { path = "../.." }
# ///
"""Read-only backend fixture for contract and stdio integration tests."""

from dataclasses import dataclass, replace
from pathlib import Path

from csp_sdk.backend import (
    Backend,
    BackendOperations,
    CraftListPage,
    CraftListRequest,
    FetchResult,
    ResolveResult,
    SearchRequest,
    SearchResult,
    StoreAudience,
    UriPrefixAddressing,
)
from csp_sdk.errors import NotFoundError, PermissionDeniedError, Resource, ResourceKind
from csp_sdk.model import encode_index
from csp_sdk.model.catalog import SearchEntry, parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, RevisionFiles, catalog_entry, verify_revision
from csp_sdk.server import serve_stdio
from csp_sdk.toolbox.listing import list_page
from csp_sdk.toolbox.literal_search import metadata_search

STORE = StoreUri("csp+demo://example/store")
URI = CraftUri(STORE, "craft_4z3gq4mysx9j79mr9dby5grfgq")
DIGEST = "sha256:c942a6401187adf17a7de4302f358ca9293718fcdbb4ef00e598aead27e19d1c"


class FixtureRetrieval:
    """Retrieve one immutable fixture using only portable CSP objects."""

    def __init__(self, revision: FetchResult) -> None:
        self.revision = revision

    def fetch(self, uri: CraftUri) -> FetchResult:
        """Return the selected revision or a standard protocol error."""
        if uri.store != self.revision.uri.store:
            raise NotFoundError("No such store", resource=Resource(kind=ResourceKind.STORE))
        if uri.id != self.revision.uri.id:
            raise NotFoundError("No such Craft", resource=Resource(kind=ResourceKind.CRAFT))
        if uri.digest and uri.digest != self.revision.index.default_revision_digest:
            raise NotFoundError("No such revision", resource=Resource(kind=ResourceKind.REVISION))
        return replace(self.revision, uri=uri)

    def list_crafts(self, request: CraftListRequest) -> CraftListPage:
        """Page the store's one-Craft catalog derived from the verified revision."""
        if request.store != self.revision.uri.store:
            raise NotFoundError("No such store", resource=Resource(kind=ResourceKind.STORE))
        return list_page((self._summary(request.store),), request)

    def search(self, request: SearchRequest) -> SearchResult:
        """Search the store's one-Craft catalog by metadata only."""
        return metadata_search((self._summary(self.revision.uri.store),), request)

    def _summary(self, store: StoreUri) -> SearchEntry:
        index = self.revision.index
        revision = verify_revision(self.revision.files, index.default_revision_digest)
        return parse_summary(dump(catalog_entry(str(store), index, revision)))


class FixtureResolution:
    """Expose canonical store metadata and audience scope."""

    def __init__(self, result: ResolveResult) -> None:
        self.result = result

    def resolve(self, store: StoreUri) -> ResolveResult:
        """Resolve the fixture store metadata and audience scope."""
        if store != STORE:
            raise PermissionDeniedError("No readable store")
        return self.result


def make_fixture() -> tuple[FixtureRetrieval, FixtureResolution]:
    """Build independently controlled retrieval and resolution fixtures."""
    root = Path(__file__).parent / "reference-revision"
    files = RevisionFiles(
        (
            File("CRAFT.md", (root / "CRAFT.md").read_bytes()),
            File("craft_manifest.json", (root / "craft_manifest.json").read_bytes()),
            File("references/first-craft-signals.csv", (root / "references/first-craft-signals.csv").read_bytes()),
        )
    )
    revision = verify_revision(files, DIGEST)
    metadata = dump(
        {
            "csp_spec": "0.19.0",
            "uri": str(STORE),
            "name": "example",
            "description": "Example backend",
            "guidelines": "A read-only reference revision",
            "tags": [],
            "curator": {"uri": "example.com/alice"},
        }
    )
    stamp = revision.metadata.document()["provenance"][0]["at"]
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": revision.metadata.id,
            "default_revision_digest": DIGEST,
            "updated_at": stamp,
            "revisions": {DIGEST: {"published_at": stamp, "by": "example.com/alice"}},
        },
        STORE,
    )
    resolved = ResolveResult(metadata, StoreAudience(scope="personal"))
    fetched = FetchResult(CraftUri(STORE, index.id), index, files)
    return FixtureRetrieval(fetched), FixtureResolution(resolved)


@dataclass(frozen=True)
class _Backend:
    retrieval: FixtureRetrieval
    resolution: FixtureResolution

    @property
    def operations(self) -> BackendOperations:
        return BackendOperations(
            fetch=self.retrieval.fetch,
            resolve=self.resolution.resolve,
            list_crafts=self.retrieval.list_crafts,
            search=self.retrieval.search,
            content_search=False,
        )

    @property
    def addressing(self) -> UriPrefixAddressing:
        return UriPrefixAddressing("csp+demo://")


def make_backend() -> Backend:
    """Return the read-only provider with its local address policy."""
    retrieval, resolution = make_fixture()
    return _Backend(retrieval, resolution)


if __name__ == "__main__":
    serve_stdio(make_backend())
