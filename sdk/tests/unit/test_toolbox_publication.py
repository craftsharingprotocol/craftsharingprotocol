"""Publication checks against independent bytes and injected source retrieval."""

from copy import deepcopy
from dataclasses import replace

import pytest
from helpers import ID, LATER, OTHER_ID, RPC_STORE, RPC_URI, build_revision, response, valid_metadata

from csp_sdk.backend import FetchResult, StoreAudience
from csp_sdk.errors import ErrorDetails, OperationError
from csp_sdk.model import CraftIndex, CraftUri, RevisionFiles, StoreUri
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, join_craft_document
from csp_sdk.model.errors import InvalidDataError, PublicationPolicyError
from csp_sdk.model.revision import (
    File,
    VerifiedCraftMetadata,
    VerifiedRevision,
    build_authored_revision,
    verify_revision,
)
from csp_sdk.toolbox.publication import PublicationChecks

UPSTREAM = StoreUri("csp+demo://upstream/store")


def test_prepare_reads_only_the_claimed_source() -> None:
    """No source means no I/O; a pinned source is passed unchanged to the fetch callback."""
    original = response(UPSTREAM)
    calls = []

    def fetch(uri: CraftUri) -> FetchResult:
        calls.append(uri)
        return replace(original, uri=uri)

    checks = PublicationChecks(fetch)
    assert checks.prepare(RPC_URI, original.files).revision.digest == original.index.default_revision_digest
    assert calls == []
    source = CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
    prepared = checks.prepare(RPC_URI, original.files, source)
    assert prepared.revision.digest == source.digest
    assert calls == [source]


@pytest.mark.parametrize("fault", ["pinned-destination", "unpinned-source", "source-id", "same-store"])
def test_invalid_addresses_do_not_fetch(fault: str) -> None:
    """Reject invalid publication addresses before any remote access."""
    original = response(UPSTREAM)
    uri = RPC_URI
    source = CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
    if fault == "pinned-destination":
        uri = CraftUri(RPC_STORE, ID, original.index.default_revision_digest)
    elif fault == "unpinned-source":
        source = CraftUri(UPSTREAM, ID)
    elif fault == "source-id":
        source = CraftUri(UPSTREAM, OTHER_ID, original.index.default_revision_digest)
    else:
        source = CraftUri(RPC_STORE, ID, original.index.default_revision_digest)
    checks = PublicationChecks(lambda _: pytest.fail("unexpected fetch"))
    with pytest.raises(OperationError) as error:
        checks.prepare(uri, original.files, source)
    assert error.value.code == "InvalidParameter"


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("NotFound", None),
        ("PermissionDenied", None),
        ("Unavailable", None),
        ("Unauthenticated", None),
        ("InvalidParameter", None),
        ("UnsupportedScheme", "backend_scope_mismatch"),
    ],
)
def test_unreadable_source_remains_a_claim(code: str, reason: str | None) -> None:
    """An inaccessible source does not prevent otherwise valid publication."""
    original = response(UPSTREAM)

    def fetch(_uri: CraftUri) -> FetchResult:
        raise OperationError.from_code(code, "source unavailable", details=ErrorDetails(reason=reason))

    checks = PublicationChecks(fetch)
    source = CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
    prepared = checks.prepare(RPC_URI, original.files, source)
    assert prepared.revision.digest == source.digest


@pytest.mark.parametrize(
    ("code", "reason"),
    [("InvalidStoredData", None), ("UnsupportedScheme", None), ("Unauthenticated", "authentication_changed")],
)
def test_source_failure_is_not_treated_as_inaccessible(code: str, reason: str | None) -> None:
    """Unexpected backend failures, and a login that changed mid-check, must propagate to the caller."""
    original = response(UPSTREAM)

    def fetch(_uri: CraftUri) -> FetchResult:
        raise OperationError.from_code(code, "source retrieval failed", details=ErrorDetails(reason=reason))

    with pytest.raises(OperationError, match="source retrieval failed"):
        PublicationChecks(fetch).prepare(
            RPC_URI, original.files, CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
        )


@pytest.mark.parametrize("fault", ["digest", "identity", "history", "store"])
def test_accessible_source_is_verified(fault: str) -> None:
    """Available source bytes must satisfy their claimed digest, identity, and derivation history."""
    original = response(UPSTREAM)
    destination = original.files
    data = valid_metadata()
    if fault == "identity":
        data["id"] = OTHER_ID
    else:
        data["description"] = "Changed metadata"
    changed, selected = build_revision(data)
    source = CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
    if fault == "history":
        destination = changed
    elif fault != "store":
        original = replace(original, files=changed)
        if fault == "identity":
            source = CraftUri(UPSTREAM, ID, selected)
    result_uri = CraftUri(RPC_STORE, source.id, source.digest) if fault == "store" else source
    with pytest.raises(OperationError) as error:
        PublicationChecks(lambda _: replace(original, uri=result_uri)).prepare(RPC_URI, destination, source)
    assert error.value.code == ("InvalidSubmission" if fault == "history" else "InvalidStoredData")


def test_derived_source_with_preserved_history() -> None:
    """Accept a changed revision whose first added event binds the verified source."""
    original = response(UPSTREAM)
    data = valid_metadata()
    data["description"] = "Changed metadata"
    data["provenance"].append(
        {
            **deepcopy(data["provenance"][0]),
            "action": "revised",
            "at": LATER,
            "parent": original.index.default_revision_digest,
        }
    )
    files, selected = build_revision(data)
    source = CraftUri(UPSTREAM, ID, original.index.default_revision_digest)
    prepared = PublicationChecks(lambda uri: replace(original, uri=uri)).prepare(RPC_URI, files, source)
    assert prepared.revision.digest == selected


def test_destination_checks_current_visibility() -> None:
    """Apply the destination's observed audience to the model publication policy."""
    data = valid_metadata()
    data["evidence"] = [{"summary": "Internal result", "allowed_audience": {"scope": "personal"}}]
    revision = _new_revision(data)
    checks = PublicationChecks(lambda _: pytest.fail("unexpected source fetch"))
    prepared = checks.prepare(RPC_URI, revision.files)

    def read(*_: object) -> None:
        pytest.fail("unexpected retained revision read")

    params = {"read_metadata": read, "read_revision": read, "retained": False}
    accepted = checks.plan(
        RPC_URI, prepared, "github.com/alice", None, LATER, audience=StoreAudience(scope="personal"), **params
    )
    assert accepted.default_revision_digest == revision.digest
    with pytest.raises(PublicationPolicyError):
        checks.plan(
            RPC_URI, prepared, "github.com/alice", None, LATER, audience=StoreAudience(scope="public"), **params
        )


def _new_revision(data: dict) -> VerifiedRevision:
    entrypoint = File(CRAFT_DOCUMENT_FILENAME, join_craft_document(data, "Retry carefully.\n"))
    return build_authored_revision(RevisionFiles((entrypoint,)))


def test_update_planning_requires_only_verified_previous_metadata() -> None:
    """A new revision can extend history without reading the previous attachments."""
    original = response(RPC_STORE)
    previous = verify_revision(original.files, original.index.default_revision_digest)
    data = valid_metadata()
    data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": previous.digest})
    revision = _new_revision(data)
    checks = PublicationChecks(lambda _: pytest.fail("unexpected source fetch"))

    result = checks.plan(
        RPC_URI,
        checks.prepare(RPC_URI, revision.files),
        "github.com/alice",
        original.index,
        LATER,
        read_metadata=lambda _: VerifiedCraftMetadata(previous.digest, previous.metadata),
        read_revision=lambda *_: pytest.fail("previous attachments must not be read"),
        retained=False,
        audience=StoreAudience(scope="personal"),
    )

    assert result.default_revision_digest == revision.digest
    assert result.revisions[previous.digest] == original.index.revisions[previous.digest]


@pytest.mark.parametrize("listed", [False, True])
def test_selected_retained_revision_requires_complete_verification(*, listed: bool) -> None:
    """Published and unlisted retained snapshots cannot bypass payload verification."""
    original = response(RPC_STORE)
    previous = verify_revision(original.files, original.index.default_revision_digest)
    data = valid_metadata()
    data["provenance"].append({**deepcopy(data["provenance"][0]), "action": "revised", "parent": previous.digest})
    revision = previous if listed else _new_revision(data)
    checks = PublicationChecks(lambda _: pytest.fail("unexpected source fetch"))

    def invalid_payload(_index: CraftIndex, _selected: str) -> VerifiedRevision:
        raise InvalidDataError("attachment", "retained payload failed verification")

    with pytest.raises(OperationError) as error:
        checks.plan(
            RPC_URI,
            checks.prepare(RPC_URI, revision.files),
            "github.com/alice",
            original.index,
            LATER,
            read_metadata=lambda _: VerifiedCraftMetadata(previous.digest, previous.metadata),
            read_revision=invalid_payload,
            retained=not listed,
            audience=StoreAudience(scope="personal"),
        )
    assert error.value.code == "InvalidStoredData"
