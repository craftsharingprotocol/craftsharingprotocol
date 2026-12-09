"""Direct file search retains complete revision verification and literal semantics."""

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import ID, RPC_STORE, MemoryFileSnapshot, build_revision, response

from csp_sdk.backend import SearchQuery, SearchRequest
from csp_sdk.errors import OperationError
from csp_sdk.model import CraftIndex, encode_index
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.revision import File, catalog_entry, inspect_manifest, verify_revision_files
from csp_sdk.toolbox import file_store
from csp_sdk.toolbox.file_store import revision_root
from csp_sdk.toolbox.literal_search import LiteralSearch, prepare_content


def inputs(
    *extra: File, manifest_patch: Callable[[dict], None] | None = None, raw_metadata: bytes | None = None
) -> tuple[MemoryFileSnapshot, CraftIndex]:
    """Build the direct file adapter from independently hashed source bytes."""
    files, digest = build_revision(extra=extra, manifest_patch=manifest_patch, raw_metadata=raw_metadata)
    data = response(RPC_STORE).index.document()
    data["revisions"] = {digest: next(iter(data["revisions"].values()))}
    data["default_revision_digest"] = digest
    index = encode_index(data, RPC_STORE)
    prefix = revision_root(ID, digest)
    snapshot = MemoryFileSnapshot({prefix + file.path: replace(file, path=prefix + file.path) for file in files.files})
    return snapshot, index


@pytest.mark.parametrize("query", ["STRASSE", "needle", "retry.*"])
@pytest.mark.parametrize("sensitive", [False, True])
def test_direct_file_evidence_matches_bundle(query: str, *, sensitive: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A direct read preserves Unicode, LF positions, omissions and evidence bounds."""
    snapshot, index = inputs(
        File("content/example.txt", ("Straße needle\r\n" * 8).encode()),
        File("content/invalid.txt", b"\xff"),
        File("content/large.txt", b"x" * 1_048_577),
    )
    reader = snapshot.reader()
    verified = reader.revision(index, index.default_revision_digest)
    expected = prepare_content(verified)
    entry = parse_summary(dump(catalog_entry(str(RPC_STORE), index, verified)))
    monkeypatch.setattr(file_store, "verify_revision", Mock(side_effect=AssertionError("unexpected bundle")))
    snapshot.reads.clear()
    actual = reader.search_content(index, index.default_revision_digest)
    assert actual == expected
    matcher = LiteralSearch(SearchRequest(query=SearchQuery(query, case_sensitive=sensitive), target="all"))
    assert matcher.scan(entry, actual) == matcher.scan(entry, expected)
    paths = [path for path, _, _ in snapshot.reads]
    assert len(paths) == len(set(paths)) == len(snapshot.files)


@pytest.mark.parametrize("fault", ["bytes", "size", "mode", "missing", "unlisted", "directory"])
def test_direct_file_search_rejects_invalid_revisions(fault: str) -> None:
    """No text is returned when any selected revision input fails verification."""
    snapshot, index = inputs(File("content/example.txt", b"needle"))
    prefix = revision_root(ID, index.default_revision_digest)
    path = prefix + "content/example.txt"
    if fault == "missing":
        del snapshot.entries[path]
    elif fault == "unlisted":
        snapshot.entries[prefix + "content/unlisted.txt"] = "file"
    elif fault == "directory":
        snapshot.entries[prefix + "content/empty"] = "directory"
    else:
        file = snapshot.files[path]
        snapshot.files[path] = (
            replace(file, executable=True)
            if fault == "mode"
            else replace(file, content=b"fault!" if fault == "bytes" else b"too long")
        )
    with pytest.raises(OperationError) as error:
        snapshot.reader().search_content(index, index.default_revision_digest)
    assert error.value.code == "InvalidStoredData"
    assert error.value.details.resource.kind == (
        "revision" if fault in {"missing", "unlisted", "directory"} else "file"
    )
    assert isinstance(error.value.__cause__, (IntegrityError, InvalidDataError))


@pytest.mark.parametrize("fault", ["duplicate", "incomplete"])
def test_stream_verification_requires_exact_membership(fault: str) -> None:
    """An iterator cannot claim complete verification with repeated or absent files."""
    files, digest = build_revision()
    manifest = inspect_manifest(files.get("craft_manifest.json"), digest)
    payloads = [file for file in files.files if file.path != "craft_manifest.json"]
    payloads = [*payloads, payloads[0]] if fault == "duplicate" else payloads[:-1]
    with pytest.raises((IntegrityError, InvalidDataError)):
        verify_revision_files(manifest, iter(payloads))


def test_direct_search_checks_frontmatter_after_matching_hashes() -> None:
    """A document matching its hash must still satisfy metadata rules."""
    snapshot, index = inputs(raw_metadata=b"unknown: true\n")
    with pytest.raises(OperationError) as error:
        snapshot.reader().search_content(index, index.default_revision_digest)
    assert error.value.public_data() == {
        "reason": "invalid_data",
        "resource": {"kind": "craft_metadata", "path": "CRAFT.md"},
    }


def test_unsupported_media_still_requires_byte_integrity() -> None:
    """An omitted binary file cannot hide a failed revision integrity check."""

    def patch(manifest: dict) -> None:
        manifest["assets"]["content/binary.bin"]["media_type"] = "application/octet-stream"

    snapshot, index = inputs(File("content/binary.bin", b"needle"), manifest_patch=patch)
    prepared = snapshot.reader().search_content(index, index.default_revision_digest)
    binary = next(file for file in prepared.files if file.path == "content/binary.bin")
    assert binary.reason == "unsupported_media_type"
    path = revision_root(ID, index.default_revision_digest) + binary.path
    snapshot.files[path] = replace(snapshot.files[path], content=b"fault!")
    with pytest.raises(OperationError) as error:
        snapshot.reader().search_content(index, index.default_revision_digest)
    assert error.value.public_data() == {
        "reason": "file_mismatch",
        "resource": {"kind": "file", "path": "content/binary.bin"},
    }
    assert isinstance(error.value.__cause__, IntegrityError)
