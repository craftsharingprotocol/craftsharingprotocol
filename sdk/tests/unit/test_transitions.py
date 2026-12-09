"""Portable transitions retain immutable history and validate their explicit inputs."""

from dataclasses import replace

import pytest
from helpers import ID, LATER, OTHER_ID, STAMP, STORE, URI, build_revision, response

from csp_sdk.model import Deprecation, RevisionPublication, UserUri
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.publication import prepare_revision, select_revision, set_lifecycle
from csp_sdk.model.revision import VerifiedCraftMetadata


def test_reselection_preserves_publication_and_lifecycle() -> None:
    """Reselecting retained bytes does not rewrite their publication or revocation."""
    fetched = response(revoked=True)
    revision = prepare_revision(fetched.files, ID)
    updated = select_revision(
        STORE,
        fetched.index,
        revision,
        RevisionPublication(LATER, UserUri("github.com/bob"), None, None),
        VerifiedCraftMetadata(revision.digest, revision.metadata),
    )
    assert updated.revisions == fetched.index.revisions
    assert updated.updated_at == LATER
    assert fetched.index.updated_at == STAMP


def test_lifecycle_transition_changes_only_lifecycle_and_timestamp() -> None:
    """A detached transition retains every publication record."""
    index = response().index
    state = Deprecation(LATER, UserUri("github.com/alice"), "Review")
    updated = set_lifecycle(index, URI, state, LATER)
    assert updated.document() == {**index.document(), "deprecated": state.document(), "updated_at": LATER}
    assert index.deprecated is None


def test_prepare_revision_rejects_another_identity() -> None:
    """Manifest integrity does not substitute for destination identity."""
    with pytest.raises(InvalidDataError) as error:
        prepare_revision(build_revision()[0], OTHER_ID)
    assert error.value.path == "CRAFT.md:id"


@pytest.mark.parametrize("fault", ["missing", "digest", "identity"])
def test_selection_requires_the_authoritative_previous_metadata(fault: str) -> None:
    """History checks require metadata bound to the selected digest and Craft identity."""
    fetched = response()
    revision = prepare_revision(fetched.files, ID)
    previous = VerifiedCraftMetadata(revision.digest, revision.metadata)
    if fault == "missing":
        previous = None
    elif fault == "digest":
        previous = replace(previous, digest="sha256:" + "0" * 64)
    else:
        previous = replace(previous, metadata=replace(previous.metadata, id=OTHER_ID))
    with pytest.raises(InvalidDataError) as error:
        select_revision(
            STORE,
            fetched.index,
            prepare_revision(fetched.files, ID),
            RevisionPublication(LATER, UserUri("github.com/alice"), None, None),
            previous,
        )
    assert error.value.path == "default_revision_digest"
