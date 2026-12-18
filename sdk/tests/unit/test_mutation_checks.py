"""Mutation contracts detect acknowledged and rejected-write corruption."""

import hashlib
import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from helpers import URI, BackendStub, build_revision, response, valid_metadata

from csp_sdk.backend import (
    BackendOperations,
    FetchResult,
    LifecycleChange,
    LifecycleClear,
    MutationResult,
    UriPrefixAddressing,
)
from csp_sdk.errors import PreconditionFailedError
from csp_sdk.model import (
    CraftUri,
    Deprecation,
    RevisionFiles,
    RevisionPublication,
    Revocation,
    UserUri,
    encode_index,
    parse_index,
)
from csp_sdk.model.documents import canonical_json
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.publication import (
    prepare_revision,
    select_fetch_revision,
    select_revision,
    selection_holds,
    set_lifecycle,
)
from csp_sdk.model.revision import File, VerifiedCraftMetadata
from csp_sdk.testing import check_deprecate, check_publication_profile, check_publish, check_revoke, check_update
from csp_sdk.toolbox.publication import lifecycle_settled

ACTOR = "github.com/alice"


class _MemoryBackend:
    """A disposable store with injectable faults at the commit boundary."""

    addressing = UriPrefixAddressing("csp+https://")

    def __init__(self, fault: str = "") -> None:
        self.default_revision_digest = response()
        self.revisions = {
            self.default_revision_digest.index.default_revision_digest: self.default_revision_digest.files
        }
        self.fault = fault
        self.time = datetime(2026, 10, 20, tzinfo=UTC)

    @property
    def operations(self) -> BackendOperations:
        """Bind the fixture operations for portable contract checks."""
        return BackendOperations(fetch=self.fetch, update=self.update, deprecate=self.deprecate, revoke=self.revoke)

    def fetch(self, uri: CraftUri) -> FetchResult:
        return replace(
            self.default_revision_digest,
            uri=uri,
            files=self.revisions[select_fetch_revision(self.default_revision_digest.index, uri)],
        )

    def stamp(self, expected: str) -> str:
        if expected != self.default_revision_digest.index.digest:
            if self.fault == "rejected-write":
                self.default_revision_digest = replace(
                    self.default_revision_digest,
                    index=encode_index(
                        {**self.default_revision_digest.index.document(), "updated_at": "2026-10-21T00:00:00.000Z"},
                        URI.store,
                    ),
                )
            if self.fault != "accept-stale":
                raise PreconditionFailedError("stale")
        self.time += timedelta(milliseconds=1)
        return self.time.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def update(
        self, uri: CraftUri, files: RevisionFiles, expected_index_digest: str, source: CraftUri | None = None
    ) -> MutationResult:
        revision = prepare_revision(files, uri.id)
        if self.fault != "strict-retry" and selection_holds(self.default_revision_digest.index, revision):
            return MutationResult(uri, revision.digest, self.default_revision_digest.index)
        stamp = self.stamp(expected_index_digest)
        previous = prepare_revision(self.default_revision_digest.files, uri.id)
        index = select_revision(
            uri.store,
            self.default_revision_digest.index,
            revision,
            RevisionPublication(stamp, UserUri(ACTOR), source, None),
            VerifiedCraftMetadata(previous.digest, previous.metadata),
        )
        if self.fault == "lost-history":
            data = index.document()
            data["revisions"] = {revision.digest: data["revisions"][revision.digest]}
            index = encode_index(data, uri.store)
        if self.fault == "wrong-actor":
            data = index.document()
            data["revisions"][revision.digest]["by"] = "github.com/other"
            index = encode_index(data, uri.store)
        if self.fault in {"unexpected-source", "new-revocation", "separate-times"}:
            data = index.document()
            publication = data["revisions"][revision.digest]
            if self.fault == "unexpected-source":
                publication["source"] = f"csp+https://github.com/upstream/store#{uri.id}@{revision.digest}"
            elif self.fault == "new-revocation":
                publication["revoked"] = {"at": stamp, "by": ACTOR, "reason": "Unrequested"}
            else:
                publication["published_at"] = self.default_revision_digest.index.updated_at
            index = encode_index(data, uri.store)
        self.revisions[revision.digest] = files
        self.default_revision_digest = replace(self.default_revision_digest, index=index, files=files)
        if self.fault == "corrupt-bytes":
            self.revisions[previous.digest] = RevisionFiles(())
        result = MutationResult(uri, revision.digest, index)
        return replace(result, revision=previous.digest) if self.fault == "wrong-ack" else result

    def deprecate(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        return self.change(uri, state, expected_index_digest)

    def revoke(
        self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected_index_digest: str
    ) -> MutationResult:
        return self.change(uri, state, expected_index_digest)

    def change(self, uri: CraftUri, state: LifecycleChange | LifecycleClear, expected: str) -> MutationResult:
        if self.fault != "strict-retry" and lifecycle_settled(
            uri, self.default_revision_digest.index, state, actor=ACTOR
        ):
            return MutationResult(
                uri,
                uri.digest or self.default_revision_digest.index.default_revision_digest,
                self.default_revision_digest.index,
            )
        stamp = self.stamp(expected)
        event_type = Revocation if uri.digest is not None else Deprecation
        event = (
            event_type(stamp, UserUri(ACTOR), state.reason, state.replaced_by)
            if isinstance(state, LifecycleChange)
            else None
        )
        index = set_lifecycle(self.default_revision_digest.index, uri, event, stamp)
        if self.fault == "unrelated-change":
            data = index.document()
            data["revisions"]["sha256:" + "0" * 64] = {"by": ACTOR, "published_at": stamp}
            index = encode_index(data, uri.store)
        self.default_revision_digest = replace(self.default_revision_digest, index=index)
        if self.fault == "corrupt-bytes":
            self.revisions[index.default_revision_digest] = RevisionFiles(())
        return MutationResult(uri, uri.digest or index.default_revision_digest, index)


def replacement(backend: _MemoryBackend) -> RevisionFiles:
    """Extend the fixture's provenance with a new name."""
    data = valid_metadata()
    data["name"] = "renamed-craft"
    data["provenance"].append(
        {
            **deepcopy(data["provenance"][0]),
            "action": "revised",
            "parent": backend.default_revision_digest.index.default_revision_digest,
        }
    )
    return build_revision(data)[0]


@pytest.mark.parametrize("fault", ["", "separate-times"])
def test_update_contract(fault: str) -> None:
    """A well-behaved stateful implementation passes without a test-framework adapter."""
    backend = _MemoryBackend(fault)
    check_update(backend, backend, URI, replacement(backend), ACTOR)


@pytest.mark.parametrize("operation", ["publish", "update", "deprecate", "revoke"])
def test_mutation_contract_requires_implemented_operation(operation: str) -> None:
    """Unsupported contract checks fail before reading or modifying storage."""
    fetched = response()
    unread = Mock(side_effect=AssertionError("storage must not be read"))
    backend = BackendStub(BackendOperations(fetch=unread), addressing=UriPrefixAddressing("csp+https://"))
    checks = {
        "publish": lambda: check_publish(
            backend,
            backend,
            URI,
            fetched.files,
            ACTOR,
        ),
        "update": lambda: check_update(
            backend,
            backend,
            URI,
            fetched.files,
            ACTOR,
        ),
        "deprecate": lambda: check_deprecate(
            backend,
            backend,
            URI,
            LifecycleChange("Retired"),
        ),
        "revoke": lambda: check_revoke(
            backend,
            backend,
            CraftUri(URI.store, URI.id, fetched.index.default_revision_digest),
            LifecycleChange("Unsafe"),
        ),
    }
    with pytest.raises(ValueError, match=f"check_{operation} requires {operation}"):
        checks[operation]()
    unread.assert_not_called()


def _noncanonical_input(files: RevisionFiles, part: str) -> RevisionFiles:
    """Re-encode one part non-canonically; a new CRAFT.md is rehashed so prepare_revision still accepts it."""
    manifest = json.loads(files.get("craft_manifest.json").content)
    if part == "manifest":
        changed = {"craft_manifest.json": json.dumps(manifest, indent=2).encode()}
    else:
        document = files.get("CRAFT.md").content
        flow = document.replace(b'kinds:\n  - "procedure"', b'kinds: ["procedure"]')
        assert flow != document
        manifest["craft_document"] = {"sha256": hashlib.sha256(flow).hexdigest(), "size": len(flow)}
        changed = {"CRAFT.md": flow, "craft_manifest.json": canonical_json(manifest)}
    noncanonical = RevisionFiles(
        tuple(File(file.path, changed[file.path]) if file.path in changed else file for file in files.files)
    )
    prepare_revision(noncanonical, URI.id)
    return noncanonical


@pytest.mark.parametrize("part", ["manifest", "document"])
@pytest.mark.parametrize("bundle", ["original", "replacement"])
def test_publication_profile_rejects_noncanonical_input_before_calling_backend(bundle: str, part: str) -> None:
    """An input bundle that cannot be rebuilt is the caller's fault, not a backend contract failure."""
    files = response().files
    noncanonical = _noncanonical_input(files, part)
    unread = Mock(side_effect=AssertionError("storage must not be read"))
    backend = BackendStub(
        BackendOperations(fetch=unread, publish=unread, update=unread), addressing=UriPrefixAddressing("csp+https://")
    )
    bundles = {"original": files, "replacement": files, bundle: noncanonical}
    with pytest.raises(ValueError, match=r"requires a bundle with canonical CRAFT\.md and manifest bytes"):
        check_publication_profile(backend, URI, bundles["original"], bundles["replacement"])
    unread.assert_not_called()


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
def test_mutation_contract_ignores_index_encoding(operation: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reads may vary JSON whitespace without changing the committed index."""
    backend = _MemoryBackend()
    fetch = backend.fetch
    reads = 0

    def formatted(uri: CraftUri) -> FetchResult:
        nonlocal reads
        reads += 1
        result = fetch(uri)
        raw = json.dumps(result.index.document(), indent=reads % 3).encode()
        return replace(result, index=parse_index(raw, uri.store, uri.id))

    monkeypatch.setattr(backend, "fetch", formatted)
    if operation == "update":
        check_update(
            backend,
            backend,
            URI,
            replacement(backend),
            ACTOR,
        )
    elif operation == "deprecate":
        check_deprecate(
            backend,
            backend,
            URI,
            LifecycleChange("Retired"),
        )
    else:
        pinned = CraftUri(URI.store, URI.id, backend.default_revision_digest.index.default_revision_digest)
        check_revoke(
            backend,
            backend,
            pinned,
            LifecycleChange("Unsafe"),
        )


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("lost-history", "retained revision membership"),
        ("corrupt-bytes", "required file is missing"),
        ("wrong-ack", "acknowledgement digest"),
        ("accept-stale", "expected PreconditionFailed"),
        ("rejected-write", "rejected update changed committed index"),
        ("wrong-actor", "publication actor"),
        ("unexpected-source", "source or revocation"),
        ("new-revocation", "source or revocation"),
    ],
)
def test_update_contract_catches_fault(fault: str, message: str) -> None:
    """Both successful and rejected writes must preserve the advertised guarantees."""
    backend = _MemoryBackend(fault)
    with pytest.raises((InvalidDataError, IntegrityError), match=message):
        check_update(
            backend,
            backend,
            URI,
            replacement(backend),
            ACTOR,
        )


@pytest.mark.parametrize("operation", ["update", "deprecate", "revoke"])
def test_mutation_contract_requires_identical_retries_to_succeed(operation: str) -> None:
    """A backend that rejects a request whose intended result already holds fails the contract."""
    backend = _MemoryBackend("strict-retry")
    pinned = CraftUri(URI.store, URI.id, backend.default_revision_digest.index.default_revision_digest)
    checks = {
        "update": lambda: check_update(backend, backend, URI, replacement(backend), ACTOR),
        "deprecate": lambda: check_deprecate(backend, backend, URI, LifecycleChange("Retired")),
        "revoke": lambda: check_revoke(backend, backend, pinned, LifecycleChange("Unsafe")),
    }
    with pytest.raises(PreconditionFailedError):
        checks[operation]()


@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
@pytest.mark.parametrize("fault", ["", "unrelated-change", "corrupt-bytes", "accept-stale", "rejected-write"])
def test_lifecycle_contract(operation: str, fault: str) -> None:
    """Set and clear operations preserve content and reject stale preconditions."""
    backend = _MemoryBackend(fault)

    def check() -> None:
        if operation == "deprecate":
            check_deprecate(
                backend,
                backend,
                URI,
                LifecycleChange("Retired"),
            )
        else:
            pinned = CraftUri(URI.store, URI.id, backend.default_revision_digest.index.default_revision_digest)
            check_revoke(
                backend,
                backend,
                pinned,
                LifecycleChange("Unsafe"),
            )

    if fault:
        messages = {
            "unrelated-change": "unrelated index fields",
            "corrupt-bytes": "required file is missing",
            "accept-stale": "expected PreconditionFailed",
            "rejected-write": "rejected lifecycle operation changed committed index",
        }
        with pytest.raises((InvalidDataError, IntegrityError), match=messages[fault]):
            check()
    else:
        check()
