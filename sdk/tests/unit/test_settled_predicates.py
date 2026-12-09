"""Shared predicates decide when a mutation's intended result already holds."""

import pytest
from helpers import ID, LATER, STAMP, STORE, URI, response
from test_publication_ack import replacement

from csp_sdk.backend import LifecycleChange, LifecycleClear
from csp_sdk.model import CraftIndex, CraftUri, StoreUri, encode_index
from csp_sdk.model.publication import (
    first_publication_holds,
    lifecycle_holds,
    prepare_revision,
    revision_deleted,
    selection_holds,
)
from csp_sdk.toolbox.publication import lifecycle_settled, publication_settled, revision_deletion_settled

PUBLISHER = "github.com/publisher"
SOURCE = CraftUri(StoreUri("csp+https://github.com/alice/upstream"), ID, "sha256:" + "a" * 64)
OTHER = "sha256:" + "b" * 64
RETIRED = LifecycleChange("Retired")


def changed(**changes: object) -> CraftIndex:
    """Return the fixture index with top-level changes and changes to its default revision record."""
    document = response().index.document()
    record = document["revisions"][document["default_revision_digest"]]
    for key, value in changes.items():
        if key in {"by", "source", "revoked", "deleted"}:
            record[key] = value
        else:
            document[key] = value
    return encode_index(document, STORE)


def with_other(**record: object) -> CraftIndex:
    """Return the fixture index with a second, non-default revision record."""
    document = response().index.document()
    document["revisions"][OTHER] = {"published_at": STAMP, "by": PUBLISHER, **record}
    return encode_index(document, STORE)


REVISION = prepare_revision(response().files, ID)


@pytest.mark.parametrize(
    ("index", "by", "source", "holds"),
    [
        pytest.param(response().index, PUBLISHER, None, True, id="same"),
        pytest.param(None, PUBLISHER, None, False, id="absent"),
        pytest.param(response().index, "github.com/other", None, False, id="other-actor"),
        pytest.param(response().index, PUBLISHER, SOURCE, False, id="added-source"),
        pytest.param(changed(source=str(SOURCE)), PUBLISHER, SOURCE, True, id="same-source"),
        pytest.param(changed(source=str(SOURCE)), PUBLISHER, None, False, id="dropped-source"),
        pytest.param(with_other(), PUBLISHER, None, False, id="second-revision"),
        pytest.param(changed(updated_at=LATER), PUBLISHER, None, True, id="later-time"),
        pytest.param(
            changed(updated_at=LATER, deprecated={"at": LATER, "by": PUBLISHER, **RETIRED.document()}),
            PUBLISHER,
            None,
            True,
            id="deprecated-since",
        ),
    ],
)
def test_first_publication_holds(index: CraftIndex | None, by: str, source: CraftUri | None, *, holds: bool) -> None:
    """Only the same single publication by the same actor and source holds, apart from assigned times."""
    assert first_publication_holds(index, REVISION, by, source) is holds
    assert publication_settled(index, REVISION, by, source, expected=None) is holds


def test_selection_holds_for_the_default_revision() -> None:
    """Replay checks the entire revision through its digest."""
    published = response()
    files, result = replacement(published, None)
    revision = prepare_revision(files, ID)
    assert selection_holds(published.index, REVISION)
    assert not selection_holds(None, REVISION)
    assert not selection_holds(published.index, revision)
    assert selection_holds(result.index, revision)
    assert publication_settled(published.index, REVISION, "github.com/other", SOURCE, expected="sha256:" + "0" * 64)
    assert not publication_settled(published.index, revision, PUBLISHER, None, expected=published.index.digest)


def lifecycle_index(target: str | None, state: dict | None) -> CraftIndex:
    """Set a deprecation or a revocation on the fixture index at LATER."""
    document = response().index.document()
    document["updated_at"] = LATER
    if state is not None:
        event = {"at": STAMP, "by": PUBLISHER, **state}
        if target == "deprecated":
            document["deprecated"] = event
        else:
            document["revisions"][document["default_revision_digest"]]["revoked"] = event
    return encode_index(document, STORE)


@pytest.mark.parametrize("target", ["deprecated", "revoked"])
def test_lifecycle_holds_ignores_only_the_time(target: str) -> None:
    """A lifecycle state holds when it equals the request apart from at, or when both are absent."""
    uri = URI if target == "deprecated" else CraftUri(STORE, ID, response().index.default_revision_digest)
    requested = {"by": PUBLISHER, **RETIRED.document()}
    current = lifecycle_index(target, requested)
    assert lifecycle_holds(current, uri, requested)
    assert lifecycle_settled(uri, current, RETIRED, actor=PUBLISHER)
    assert not lifecycle_holds(current, uri, None)
    assert not lifecycle_holds(current, uri, {**requested, "reason": "Other"})
    assert not lifecycle_holds(current, uri, {**requested, "by": "github.com/other"})
    replaced = {**requested, "replaced_by": [str(SOURCE)]}
    assert not lifecycle_holds(current, uri, replaced)
    assert lifecycle_holds(lifecycle_index(target, replaced), uri, replaced)
    cleared = lifecycle_index(None, None)
    assert lifecycle_holds(cleared, uri, None)
    assert lifecycle_settled(uri, cleared, LifecycleClear("Review complete"), actor=PUBLISHER)
    assert not lifecycle_holds(cleared, uri, requested)
    assert not lifecycle_settled(uri, None, LifecycleClear("Review complete"), actor=PUBLISHER)


def test_lifecycle_holds_only_for_the_addressed_entity() -> None:
    """A deprecation never satisfies a revocation, and a missing or deleted revision never holds."""
    deprecated = lifecycle_index("deprecated", RETIRED.document())
    pinned = CraftUri(STORE, ID, deprecated.default_revision_digest)
    assert not lifecycle_holds(deprecated, pinned, RETIRED.document())
    assert lifecycle_holds(deprecated, pinned, None)
    assert not lifecycle_holds(deprecated, CraftUri(STORE, ID, "sha256:" + "0" * 64), None)
    deleted = with_other(deleted={"at": STAMP, "by": PUBLISHER})
    assert not lifecycle_holds(deleted, CraftUri(STORE, ID, OTHER), None)


def test_revision_deleted() -> None:
    """Only a pinned, listed revision with a deletion record is already deleted."""
    deleted = with_other(deleted={"at": STAMP, "by": PUBLISHER})
    assert revision_deleted(deleted, CraftUri(STORE, ID, OTHER))
    assert revision_deletion_settled(CraftUri(STORE, ID, OTHER), deleted)
    assert not revision_deleted(with_other(), CraftUri(STORE, ID, OTHER))
    assert not revision_deleted(deleted, CraftUri(STORE, ID, deleted.default_revision_digest))
    assert not revision_deleted(deleted, CraftUri(STORE, ID, "sha256:" + "0" * 64))
    assert not revision_deleted(deleted, URI)
    assert not revision_deletion_settled(CraftUri(STORE, ID, OTHER), None)
