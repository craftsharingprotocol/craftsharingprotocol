"""Initial revision construction preserves authored content and explicit caller attribution."""

import pytest
from helpers import ID

from csp_sdk.model import UserUri
from csp_sdk.model.craft_document import split_craft_document
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    VerifiedRevision,
    complete_authored_revision,
    verify_revision,
)

BY = UserUri("local/0123456789ab")
AT = "2026-11-05T01:02:03.456Z"
FIELDS = (
    "name: api-clients__retry-with-backoff\n"
    "description: Exponential backoff with jitter for transient API failures.\n"
    "kinds: [procedure]\n"
    "applicability_contexts:\n"
    "  - An API client receives HTTP 429 and must keep request traffic bounded.\n"
)
BODY = "# Retry with backoff\n"
NOTES = File("references/notes.md", b"Related notes.\n")
SCRIPT = File("scripts/run.sh", b"#!/bin/sh\n", executable=True)


def authored(*extra: File) -> RevisionFiles:
    """Build input with only author-owned metadata."""
    return RevisionFiles((File("CRAFT.md", f"---\n{FIELDS}---\n{BODY}".encode()), *extra))


def complete(files: RevisionFiles, client: str = "sdk") -> VerifiedRevision:
    """Supply an explicit environment, stable identity and deterministic timestamp."""
    return complete_authored_revision(
        files,
        identity=ID,
        by=BY,
        at=AT,
        environment={"csp.client.name": client, "csp.client.version": "0.1.0"},
    )


@pytest.mark.parametrize("client", ["cli", "mcp", "plugin", "sdk", "api", "Acme Workbench", "Équipe CSP"])
def test_completed_revision_records_its_actual_caller(client: str) -> None:
    """Every protocol client can construct a verified initial revision without CLI imports."""
    revision = complete(authored(), client)
    assert revision.metadata.id == ID
    assert split_craft_document(revision.files.get("CRAFT.md").content)[1] == BODY
    assert revision.metadata.document()["provenance"] == [
        {
            "action": "created",
            "at": AT,
            "by": BY,
            "environment": {"csp.client.name": client, "csp.client.version": "0.1.0"},
        }
    ]
    assert verify_revision(revision.files, revision.digest) == revision


def test_supporting_files_and_authored_input_are_preserved() -> None:
    """Construction changes only the copied Craft document and adds its manifest."""
    files = authored(NOTES, SCRIPT)
    before = files.files
    revision = complete(files)
    assert revision.files.get(NOTES.path) == NOTES
    assert revision.files.get(SCRIPT.path) == SCRIPT
    assert files.files == before
    assert complete(files).digest == revision.digest


def test_complete_revision_is_not_reinterpreted_as_initial_authoring() -> None:
    """An existing manifest prevents replacing an already completed document."""
    with pytest.raises(InvalidDataError, match=f"without {CRAFT_MANIFEST_FILENAME}"):
        complete(authored(File(CRAFT_MANIFEST_FILENAME, b"{}")))


def test_missing_document_fails_before_a_revision_is_built() -> None:
    """Supporting files alone cannot establish Craft identity or provenance."""
    with pytest.raises(IntegrityError, match=r"CRAFT\.md"):
        complete(RevisionFiles((NOTES,)))
