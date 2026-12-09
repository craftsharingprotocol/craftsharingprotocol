"""Portable file-store reading with an independent in-memory snapshot adapter."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import (
    ID,
    LATER,
    OTHER_ID,
    RPC_STORE,
    MemoryFileSnapshot,
    file_store_snapshot,
    raises_cause,
    store_metadata,
)

from csp_sdk.errors import DeletedError, ErrorDetails, OperationError, PermissionDeniedError, Resource
from csp_sdk.model import Deletion
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.publication import delete_craft
from csp_sdk.model.revision import File
from csp_sdk.toolbox.file_store import FileStoreReader, PrefixIndex


class TestFileStoreReads:
    """Read exact documents and verified revisions without a Git implementation."""

    def test_scoped_adapter_avoids_full_listing(self) -> None:
        """A targeted reader can verify a revision without enumerating the store."""
        snapshot, expected = file_store_snapshot()
        prefixes = PrefixIndex(snapshot.entries)

        def forbidden() -> dict:
            pytest.fail("single-Craft read requested a complete listing")

        source = FileStoreReader(RPC_STORE, forbidden, snapshot.read, scoped_entries=prefixes.entries_for)
        index = source.index(ID)
        assert index is not None
        assert source.revision(index, index.default_revision_digest).digest == expected.index.default_revision_digest

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param(None, id="missing"),
            b"",
            b"# Team craft store\nReusable techniques for our team.\n",
            b"\xff",
            b'---\ncsp_spec: "9.0"\n---\nlink',
            b'---\ncsp_spec: "0.19.0"\n---\nno link',
            b'---\ncsp_spec: "0.19.0"\n---\nhttps://example.com/unrelated',
            pytest.param(b"x" * 1_048_577, id="large"),
        ],
    )
    def test_store_metadata_ignores_readme(self, raw: bytes | None) -> None:
        """README documentation is never read or used to validate store metadata."""
        snapshot, expected = file_store_snapshot()
        path = ".csp_store/README.md"
        if raw is None:
            del snapshot.files[path]
            del snapshot.entries[path]
        else:
            snapshot.files[path] = File(path, raw)
        assert snapshot.reader().store_metadata() == store_metadata(expected.uri.store)
        assert snapshot.reads == [(".csp_store/csp_store.json", 1_048_576, None)]

    def test_roundtrip(self) -> None:
        """Preserve store bytes, index bytes, revision bytes, and selected identity."""
        snapshot, expected = file_store_snapshot()
        reader = snapshot.reader()
        assert reader.store_metadata() == store_metadata(expected.uri.store)
        index = reader.indices()[ID]
        assert index.raw == expected.index.raw
        revision = reader.revision(index, index.default_revision_digest)
        assert revision.digest == expected.index.default_revision_digest
        assert {f.path: f for f in revision.files.files} == {f.path: f for f in expected.files.files}

    def test_metadata_avoids_content_reads(self) -> None:
        """Discovery reads only the manifest and metadata with exact declared sizes."""
        snapshot, expected = file_store_snapshot()
        metadata = snapshot.reader().metadata(expected.index)
        assert metadata.digest == expected.index.default_revision_digest
        assert metadata.metadata.id == ID
        assert [path.rsplit("/", 1)[-1] for path, _, _ in snapshot.reads] == ["craft_manifest.json", "CRAFT.md"]
        assert snapshot.reads[0][1:] == (65536, None)
        size = len(expected.files.get("CRAFT.md").content)
        assert snapshot.reads[1][1:] == (size, size)

    def test_catalog_uses_metadata_without_payload_reads(self) -> None:
        """A storage-neutral catalog covers every published Craft without content reads."""
        snapshot, expected = file_store_snapshot()
        reader = snapshot.reader()
        raw = reader.catalog()
        snapshot.reads.clear()
        entries = reader.parse_catalog(raw)
        assert len(entries) == 1
        assert entries[0].uri.store == RPC_STORE
        assert entries[0].uri.id == ID
        assert entries[0].name == "retry-helper"
        assert entries[0].default_revision_digest == expected.index.default_revision_digest
        assert not snapshot.reads

    def test_catalog_accepts_shared_verified_metadata(self) -> None:
        """Backend memoization can supply metadata through the same portable builder."""
        snapshot, expected = file_store_snapshot()
        reader = snapshot.reader()
        metadata = reader.metadata(expected.index)
        snapshot.reads.clear()
        assert reader.parse_catalog(reader.catalog(lambda _: metadata))[0].uri.id == ID
        assert [path for path, _, _ in snapshot.reads] == [f".csp_store/crafts/{ID}/craft_index.json"]

    def test_addressed_index_ignores_unrelated_corruption(self) -> None:
        """A requested index does not download or validate another Craft's index."""
        snapshot, expected = file_store_snapshot()
        other = f".csp_store/crafts/{OTHER_ID}/craft_index.json"
        snapshot.files[other] = File(other, b"not an index")
        snapshot.entries[other] = "file"
        assert snapshot.reader().index(ID) == expected.index
        assert snapshot.reads == [(f".csp_store/crafts/{ID}/craft_index.json", 1_048_576, None)]
        with pytest.raises(OperationError):
            snapshot.reader().indices()

    def test_addressed_index_missing(self) -> None:
        """An absent Craft needs no blob read."""
        snapshot, _ = file_store_snapshot()
        assert snapshot.reader().index(OTHER_ID) is None
        assert snapshot.reads == []

    def test_record_reads_an_index_or_a_tombstone(self) -> None:
        """A deleted Craft's record is its tombstone, which index() reports as Deleted."""
        snapshot, expected = file_store_snapshot()
        assert snapshot.reader().record(ID) == expected.index
        assert snapshot.reader().record(OTHER_ID) is None
        tombstone = delete_craft(expected.index, Deletion(LATER, "github.com/alice"))
        path = f".csp_store/crafts/{ID}/craft_index.json"
        snapshot.files[path] = File(path, tombstone.raw)
        snapshot.reads.clear()
        assert snapshot.reader().record(ID) == tombstone
        assert snapshot.reads == [(path, 1_048_576, None)]
        with pytest.raises(DeletedError):
            snapshot.reader().index(ID)

    def test_record_rejects_a_directory_that_lost_its_index(self) -> None:
        """A Craft directory without its authoritative index needs recovery, not a fresh publication."""
        snapshot, _ = file_store_snapshot()
        path = f".csp_store/crafts/{ID}/craft_index.json"
        del snapshot.files[path]
        del snapshot.entries[path]
        with pytest.raises(OperationError) as error:
            snapshot.reader().record(ID)
        assert error.value.code == "InvalidStoredData"

    def test_revision_bounds_each_payload_read(self) -> None:
        """Bound each payload by its manifest size rather than a global download limit."""
        snapshot, expected = file_store_snapshot()
        snapshot.reader().revision(expected.index, expected.index.default_revision_digest)
        assert snapshot.reads[0][1:] == (65536, None)
        for path, maximum, size in snapshot.reads[1:]:
            assert maximum == size == len(snapshot.files[path].content)

    @pytest.mark.parametrize("path", ["craft_manifest.json", "CRAFT.md"])
    def test_revision_file_reads_only_identity_and_requested_bytes(self, path: str) -> None:
        """A partial read verifies its manifest, identity, and selected file with exact bounds."""
        snapshot, expected = file_store_snapshot()
        result = snapshot.reader().revision_file(expected.index, expected.index.default_revision_digest, path)
        assert result == expected.files.get(path)
        names = [stored.rsplit("/", 1)[-1] for stored, _, _ in snapshot.reads]
        assert names == ["craft_manifest.json", "CRAFT.md", *(["CRAFT.md"] if path.startswith("references/") else [])]
        assert snapshot.reads[0][1:] == (65536, None)
        for stored, maximum, size in snapshot.reads[1:]:
            assert maximum == size == len(snapshot.files[stored].content)

    def test_store_metadata_does_not_enumerate_entries(self) -> None:
        """Read store metadata independently of the storage tree."""
        snapshot, expected = file_store_snapshot()
        reader = FileStoreReader(RPC_STORE, lambda: pytest.fail("unexpected tree enumeration"), snapshot.read)
        assert reader.store_metadata() == store_metadata(expected.uri.store)

    def test_empty_store_ignores_unrelated_files(self) -> None:
        """An empty store may contain objects outside recognized Craft directories."""
        snapshot, expected = file_store_snapshot()
        files = {p: f for p, f in snapshot.files.items() if "/crafts/" not in p}
        files["unrelated/craft_index.json"] = File("unrelated/craft_index.json", b"not an index")
        reader = MemoryFileSnapshot(files).reader()
        assert reader.store_metadata() == store_metadata(expected.uri.store)
        assert reader.indices() == {}
        assert load(reader.catalog(), "catalog") == {"csp_spec": "0.19.0", "store_uri": str(RPC_STORE), "crafts": {}}
        assert reader.parse_catalog(reader.catalog()) == ()


class TestFileStoreRejections:
    """Reject invalid documents, incomplete revisions, and identity substitution."""

    @pytest.mark.parametrize(
        "fault", ["version", "shape", "summary", "missing", "list", "foreign", "key", "embedded", "no-store"]
    )
    def test_cached_catalog_validation(self, fault: str) -> None:
        """A cached projection cannot omit, redirect or re-address authoritative membership."""
        snapshot, _ = file_store_snapshot()
        reader = snapshot.reader()
        data = load(reader.catalog(), "catalog")
        if fault == "version":
            data["csp_spec"] = "other"
        elif fault == "shape":
            data["extra"] = True
        elif fault == "summary":
            data["crafts"] = {ID: None}
        elif fault == "missing":
            data["crafts"] = {}
        elif fault == "list":
            data["crafts"] = list(data["crafts"].values())
        elif fault == "foreign":
            data["store_uri"] = "csp+demo://other/store"
        elif fault == "key":
            data["crafts"] = {"craft_invalid": data["crafts"][ID]}
        elif fault == "embedded":
            data["crafts"][ID].update(id=ID, uri=f"{RPC_STORE}#{ID}")
        else:
            del data["store_uri"]
        with pytest.raises(InvalidDataError):
            reader.parse_catalog(dump(data))

    def test_catalog_names_its_store(self) -> None:
        """A catalog states its store once, and its entries are addressed from it."""
        snapshot, _ = file_store_snapshot()
        reader = snapshot.reader()
        data = load(reader.catalog(), "catalog")
        assert data["store_uri"] == str(RPC_STORE)
        assert set(data["crafts"]) == {ID}
        assert [str(entry.uri) for entry in reader.parse_catalog(dump(data))] == [f"{RPC_STORE}#{ID}"]

    def test_cached_catalog_accepts_duplicate_names(self) -> None:
        """Duplicate names identify separate Craft IDs in the projection."""
        snapshot, _ = file_store_snapshot()
        reader = snapshot.reader()
        data = load(reader.catalog(), "catalog")
        data["crafts"][OTHER_ID] = data["crafts"][ID]
        snapshot.entries[f".csp_store/crafts/{OTHER_ID}/craft_index.json"] = "file"
        entries = reader.parse_catalog(dump(data))
        assert {entry.uri.id for entry in entries} == {ID, OTHER_ID}
        assert {entry.name for entry in entries} == {"retry-helper"}

    def test_store_identity(self) -> None:
        """A valid metadata document cannot redirect the requested store."""
        snapshot, _ = file_store_snapshot()
        path = ".csp_store/csp_store.json"
        snapshot.files[path] = replace(
            snapshot.files[path],
            content=snapshot.files[path].content.replace(str(RPC_STORE).encode(), b"csp+demo://other/store"),
        )
        with raises_cause("canonical store identity"):
            snapshot.reader().store_metadata()

    def test_executable_metadata(self) -> None:
        """Store metadata must be a non-executable regular file."""
        snapshot, _ = file_store_snapshot()
        path = ".csp_store/csp_store.json"
        snapshot.files[path] = replace(snapshot.files[path], executable=True)
        with raises_cause("metadata must not be executable"):
            snapshot.reader().store_metadata()

    @pytest.mark.parametrize("method", ["index", "indices"])
    def test_executable_index(self, method: str) -> None:
        """Authoritative indices must be non-executable."""
        snapshot, _ = file_store_snapshot()
        path = f".csp_store/crafts/{ID}/craft_index.json"
        snapshot.files[path] = replace(snapshot.files[path], executable=True)
        with raises_cause("index must not be executable"):
            getattr(snapshot.reader(), method)(*([ID] if method == "index" else []))

    @pytest.mark.parametrize("fault", ["malformed", "identity", "missing-blob"])
    def test_addressed_index_validation(self, fault: str) -> None:
        """Addressed reads retain parsing, identity, and required-byte checks."""
        snapshot, expected = file_store_snapshot()
        path = f".csp_store/crafts/{ID}/craft_index.json"
        if fault == "missing-blob":
            del snapshot.files[path]
        else:
            data = expected.index.document()
            data["id"] = OTHER_ID
            snapshot.files[path] = File(path, b"{}" if fault == "malformed" else dump(data))
        with pytest.raises(OperationError):
            snapshot.reader().index(ID)

    @pytest.mark.parametrize("identity", ["../outside", "craft_invalid"])
    def test_addressed_index_rejects_unsafe_identity(self, identity: str) -> None:
        """Reject invalid identities before constructing a storage path."""
        snapshot, _ = file_store_snapshot()
        with pytest.raises(InvalidDataError):
            snapshot.reader().index(identity)
        assert snapshot.reads == []

    def test_listing_rejects_an_index_with_a_legacy_name(self) -> None:
        """Report an invalid index when listing the store."""
        snapshot, expected = file_store_snapshot()
        data = expected.index.document()
        data.update(id=OTHER_ID, name="retry-helper")
        path = f".csp_store/crafts/{OTHER_ID}/craft_index.json"
        snapshot.files[path] = File(path, dump(data))
        snapshot.entries[path] = "file"
        with raises_cause("name") as error:
            snapshot.reader().indices()
        assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "craft_index"}}

    @pytest.mark.parametrize("method", ["index", "indices"])
    def test_orphaned_revision(self, method: str) -> None:
        """A revision without its authoritative index requires recovery."""
        snapshot, _ = file_store_snapshot()
        snapshot.entries.pop(f".csp_store/crafts/{ID}/craft_index.json")
        with raises_cause("lacks its authoritative index") as error:
            getattr(snapshot.reader(), method)(*([ID] if method == "index" else []))
        assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "craft_index"}}

    @pytest.mark.parametrize("method", ["revision", "metadata", "search_content"])
    @pytest.mark.parametrize("fault", ["extra-file", "missing-file", "empty-directory"])
    def test_revision_membership(self, fault: str, method: str) -> None:
        """Reject unlisted files, missing files, and empty directories."""
        snapshot, expected = file_store_snapshot()
        prefix = f".csp_store/crafts/{ID}/revisions/{expected.index.default_revision_digest.removeprefix('sha256:')}/"
        if fault == "missing-file":
            snapshot.entries.pop(prefix + "CRAFT.md")
        else:
            snapshot.entries[prefix + "unexpected"] = "directory" if fault == "empty-directory" else "file"
        operation = getattr(snapshot.reader(), method)
        args = () if method == "metadata" else (expected.index.default_revision_digest,)
        with raises_cause(r"manifest path set|empty or unlisted directory") as error:
            operation(expected.index, *args)
        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {"reason": "invalid_data", "resource": {"kind": "revision"}}

    def test_revision_file_does_not_enumerate_unrequested_files(self) -> None:
        """Independent file reads verify manifest membership without inspecting unrelated storage."""
        snapshot, expected = file_store_snapshot()
        snapshot.entries.clear()
        result = snapshot.reader().revision_file(expected.index, expected.index.default_revision_digest, "CRAFT.md")
        assert result == expected.files.get("CRAFT.md")
        prefix = f".csp_store/crafts/{ID}/revisions/{expected.index.default_revision_digest[7:]}/"
        assert [path for path, _, _ in snapshot.reads] == [prefix + "craft_manifest.json", prefix + "CRAFT.md"]

    def test_unpublished_digest(self) -> None:
        """Reject unlisted digests before reading any revision files."""
        snapshot, expected = file_store_snapshot()
        with pytest.raises(OperationError) as error:
            snapshot.reader().revision(expected.index, "sha256:" + "0" * 64)
        assert error.value.code == "NotFound"
        assert error.value.public_data() == {"resource": {"kind": "revision"}}
        assert snapshot.reads == []

    @pytest.mark.parametrize("published", [False, True])
    def test_reserved_path_checks_revision_before_reading(self, *, published: bool) -> None:
        """Publication lookup precedes the reserved-path error without reading revision bytes."""
        snapshot, expected = file_store_snapshot()
        selected = expected.index.default_revision_digest if published else "sha256:" + "0" * 64
        with pytest.raises(OperationError) as error:
            snapshot.reader().revision_file(expected.index, selected, "craft_index.json")
        assert error.value.code == ("InvalidParameter" if published else "NotFound")
        assert error.value.public_data() == (
            {"reason": "not_in_revision", "resource": {"kind": "craft_index"}}
            if published
            else {"resource": {"kind": "revision"}}
        )
        assert snapshot.reads == []

    @pytest.mark.parametrize("method", ["revision", "metadata", "revision_file", "search_content"])
    def test_revision_identity(self, method: str) -> None:
        """Verified bytes must still belong to the authoritative Craft ID."""
        snapshot, expected = file_store_snapshot()
        files = {p.replace(ID, OTHER_ID): replace(f, path=p.replace(ID, OTHER_ID)) for p, f in snapshot.files.items()}
        reader = MemoryFileSnapshot(files).reader()
        index = replace(expected.index, id=OTHER_ID)
        operation = getattr(reader, method)
        args = (index,) if method == "metadata" else (index, index.default_revision_digest)
        if method == "revision_file":
            args += ("CRAFT.md",)
        with raises_cause("ID does not match index") as error:
            operation(*args)
        assert error.value.public_data() == {
            "reason": "invalid_data",
            "resource": {"kind": "craft_metadata", "path": "CRAFT.md"},
        }

    @pytest.mark.parametrize("fault", ["same-size-corruption", "wrong-size", "executable"])
    def test_corrupt_payload(self, fault: str) -> None:
        """Preserve content, size, and executable-state verification through the adapter."""
        snapshot, expected = file_store_snapshot()
        path = next(p for p in snapshot.files if p.endswith("/CRAFT.md"))
        file = snapshot.files[path]
        if fault == "executable":
            snapshot.files[path] = replace(file, executable=True)
        else:
            content = b"x" * (len(file.content) + (fault == "wrong-size"))
            snapshot.files[path] = replace(file, content=content)
        error_type = InvalidDataError if fault == "wrong-size" else IntegrityError
        with pytest.raises(OperationError) as error:
            snapshot.reader().revision(expected.index, expected.index.default_revision_digest)
        assert isinstance(error.value.__cause__, error_type)
        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {
            "reason": "invalid_data" if fault == "wrong-size" else "file_mismatch",
            "resource": {"kind": "craft_metadata", "path": "CRAFT.md"},
        }

    def test_missing_required_file(self) -> None:
        """Preserve the storage adapter's missing-file error category."""
        snapshot, _ = file_store_snapshot()
        del snapshot.files[".csp_store/csp_store.json"]
        with pytest.raises(OperationError) as error:
            snapshot.reader().store_metadata()
        assert error.value.code == "InvalidStoredData"
        assert error.value.public_data() == {"resource": {"kind": "store"}}


class TestStoredResourceContext:
    """Resource context belongs to the shared operation, independent of backend diagnostics."""

    @pytest.mark.parametrize(
        ("relative", "kind"),
        [("craft_manifest.json", "craft_manifest"), ("CRAFT.md", "craft_metadata")],
    )
    @pytest.mark.parametrize("method", ["revision", "revision_file", "metadata", "search_content"])
    def test_read_failure_context(self, relative: str, kind: str, method: str) -> None:
        """All materialization paths identify the resource whose adapter read failed."""
        snapshot, expected = file_store_snapshot()
        original = snapshot.read
        failure = PermissionDeniedError("private storage diagnostic")

        def read(path: str, maximum: int, expected_size: int | None = None) -> File:
            if path.endswith("/" + relative):
                raise failure
            return original(path, maximum, expected_size)

        reader = FileStoreReader(RPC_STORE, lambda: snapshot.entries, read)
        operation = getattr(reader, method)
        args = () if method == "metadata" else (expected.index.default_revision_digest,)
        with pytest.raises(OperationError) as error:
            operation(expected.index, *args, *(["CRAFT.md"] if method == "revision_file" else []))
        assert error.value is failure
        assert error.value.code == "PermissionDenied"
        assert error.value.public_data() == {"resource": {"kind": kind, "path": relative}}

    def test_explicit_backend_details_are_preserved(self) -> None:
        """Enrichment preserves a backend's classification, reason and correlation ID."""
        snapshot, expected = file_store_snapshot()
        details = ErrorDetails(
            reason="authentication_changed",
            resource=Resource(kind="store"),
            diagnostic_id="a" * 32,
        )
        failure = OperationError.from_code("PermissionDenied", "private storage diagnostic", details=details)

        reader = FileStoreReader(RPC_STORE, lambda: snapshot.entries, Mock(side_effect=failure))
        with pytest.raises(OperationError) as error:
            reader.revision(expected.index, expected.index.default_revision_digest)
        assert error.value is failure
        assert error.value.public_data() == {
            "reason": "authentication_changed",
            "resource": {"kind": "store"},
            "diagnostic_id": "a" * 32,
        }


@pytest.mark.parametrize("resource", ["store", "index"])
@pytest.mark.parametrize("version", ["1.0.0", None, 1, ""])
def test_stored_version_classification(resource: str, version: object) -> None:
    """Only a declared unsupported version differs from structural corruption."""
    snapshot, expected = file_store_snapshot()
    path = ".csp_store/csp_store.json" if resource == "store" else f".csp_store/crafts/{ID}/craft_index.json"
    original = snapshot.files[path]
    snapshot.files[path] = replace(original, content=dump({**load(original.content, path), "csp_spec": version}))
    source = snapshot.reader()
    read = source.store_metadata if resource == "store" else lambda: source.index(expected.index.id)
    with pytest.raises(OperationError) as error:
        read()
    assert error.value.code == ("UnsupportedSpecVersion" if version == "1.0.0" else "InvalidStoredData")
    assert error.value.resource is not None
    assert error.value.resource.kind == ("store" if resource == "store" else "craft_index")
