"""Public revision authoring preserves source bytes and rejects invalid bundles."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from csp_sdk.model.craft_document import split_craft_document
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import File, RevisionFiles, build_authored_revision, build_revision, verify_revision

MEDIA_TYPES = {"CRAFT.md": "text/markdown"}
MAX_FILE_BYTES = 16_777_216
MAX_BUNDLE_BYTES = 33_554_432


@pytest.fixture
def inputs() -> RevisionFiles:
    """Load source files without the independently authored reference manifest."""
    root = Path(__file__).parents[1] / "fixtures/reference-revision"
    return RevisionFiles(tuple(File(path, (root / path).read_bytes()) for path in MEDIA_TYPES))


class TestBuilderAcceptance:
    """Author verified revisions with explicit content types and portable modes."""

    def test_preserves_bytes_and_declared_file_properties(self, inputs: RevisionFiles) -> None:
        """Keep binary files, empty files, Unicode paths, and executable states intact."""
        extra = (File("references/café.bin", b"abc", executable=True), File("references/empty", b""))
        files = RevisionFiles((*inputs.files, *extra))
        media_types = {**MEDIA_TYPES, **dict.fromkeys((f.path for f in extra), "application/octet-stream")}

        result = build_revision(files, media_types=media_types)

        manifest = result.files.get("craft_manifest.json")
        records = json.loads(manifest.content)["assets"]
        assert result.files.files[:-1] == files.files
        assert not manifest.executable
        assert records["references/café.bin"] == {
            "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "size": 3,
            "media_type": "application/octet-stream",
            "executable": True,
        }
        assert records["references/empty"]["size"] == 0
        assert result.digest == "sha256:" + hashlib.sha256(manifest.content).hexdigest()
        assert verify_revision(result.files, result.digest) == result

    def test_manifest_is_independent_of_input_order(self, inputs: RevisionFiles) -> None:
        """Equivalent file sets produce the same manifest bytes and digest."""
        first = build_revision(inputs, media_types=MEDIA_TYPES)
        second = build_revision(
            RevisionFiles(tuple(reversed(inputs.files))), media_types=dict(reversed(MEDIA_TYPES.items()))
        )

        assert first.files.get("craft_manifest.json") == second.files.get("craft_manifest.json")
        assert first.digest == second.digest

    def test_publication_reproduces_the_reference_manifest(self, inputs: RevisionFiles) -> None:
        """Generate the exact canonical manifest for the reference revision."""
        root = Path(__file__).parents[1] / "fixtures/reference-revision"
        original = (root / "craft_manifest.json").read_bytes()
        pinned = "sha256:" + hashlib.sha256(original).hexdigest()
        path = "references/first-craft-signals.csv"
        files = RevisionFiles((*inputs.files, File(path, (root / path).read_bytes())))
        media_types = {**MEDIA_TYPES, path: "text/csv"}
        fresh = build_revision(files, media_types=media_types)

        assert fresh.files.get("craft_manifest.json").content == original
        assert fresh.digest == pinned

    def test_accepts_maximum_file_size(self, inputs: RevisionFiles) -> None:
        """Accept a payload exactly at the per-file byte limit."""
        files = RevisionFiles((*inputs.files, File("references/data", b"x" * MAX_FILE_BYTES)))

        result = build_revision(files, media_types={**MEDIA_TYPES, "references/data": "application/octet-stream"})

        assert len(result.files.get("references/data").content) == MAX_FILE_BYTES

    def test_accepts_maximum_bundle_size(self, inputs: RevisionFiles) -> None:
        """Accept listed files totaling exactly the bundle byte limit."""
        remaining = MAX_BUNDLE_BYTES - MAX_FILE_BYTES - sum(len(file.content) for file in inputs.files)
        files = RevisionFiles(
            (
                *inputs.files,
                File("references/first", b"x" * MAX_FILE_BYTES),
                File("references/second", b"y" * remaining),
            )
        )

        result = build_revision(
            files,
            media_types={
                **MEDIA_TYPES,
                "references/first": "application/octet-stream",
                "references/second": "text/plain",
            },
        )

        assert sum(len(file.content) for file in result.files.files[:-1]) == MAX_BUNDLE_BYTES


class TestAuthoredRevision:
    """Fill missing media types while preserving authored file properties and validation."""

    def test_infers_types_and_preserves_body_and_supporting_files(self, inputs: RevisionFiles) -> None:
        """Use Markdown for the entrypoint, path guesses, and a binary fallback."""
        original = inputs.get("CRAFT.md").content.replace(b"---\n", b"---\n# Author comment\n", 1)
        files = RevisionFiles(
            (
                File("CRAFT.md", original),
                File("references/notes.txt", b"Notes\r\n"),
                File("scripts/tool", b"\x00\xff", executable=True),
            )
        )

        result = build_authored_revision(files)

        records = json.loads(result.files.get("craft_manifest.json").content)["assets"]
        assert {path: entry["media_type"] for path, entry in records.items()} == {
            "references/notes.txt": "text/plain",
            "scripts/tool": "application/octet-stream",
        }
        assert result.files.files[1:-1] == files.files[1:]
        published = result.files.get("CRAFT.md").content
        assert published != original
        assert split_craft_document(published)[1] == split_craft_document(original)[1]

    def test_preserves_partial_declarations(self, inputs: RevisionFiles) -> None:
        """Explicit media types override path guesses while new files receive defaults."""
        files = RevisionFiles((*inputs.files, File("references/data.txt", b"{}"), File("references/new.txt", b"New\n")))

        result = build_authored_revision(files, media_types={"references/data.txt": "application/json"})

        records = json.loads(result.files.get("craft_manifest.json").content)["assets"]
        assert {path: entry["media_type"] for path, entry in records.items()} == {
            "references/data.txt": "application/json",
            "references/new.txt": "text/plain",
        }

    @pytest.mark.parametrize(
        "extra",
        [File("../secret", b"x"), File("CRAFT.md", b"x"), File("craft_manifest.json", b"{}")],
    )
    def test_rejects_invalid_bundles(self, inputs: RevisionFiles, extra: File) -> None:
        """Inference cannot bypass path validation or rebuild an existing manifest."""
        with pytest.raises(InvalidDataError):
            build_authored_revision(RevisionFiles((*inputs.files, extra)))

    def test_rejects_invalid_declared_type(self, inputs: RevisionFiles) -> None:
        """An explicit entrypoint type must satisfy the native document contract."""
        with pytest.raises(InvalidDataError):
            build_authored_revision(inputs, media_types={"CRAFT.md": "text/plain"})


class TestBuilderRejection:
    """Reject authoring mistakes before returning a verified revision."""

    @pytest.mark.parametrize(
        "path",
        ["../secret", "references/e\u0301", "CRAFT.md", "craft.md", "CRAFT.md/child", "craft_manifest.json"],
    )
    def test_rejects_unsafe_duplicate_or_reserved_paths(self, inputs: RevisionFiles, path: str) -> None:
        """Do not normalize paths, collapse duplicates, or replace an existing manifest."""
        files = RevisionFiles((*inputs.files, File(path, b"x")))

        with pytest.raises(InvalidDataError):
            build_revision(files, media_types={**MEDIA_TYPES, path: "application/octet-stream"})

    @pytest.mark.parametrize(
        "media_types",
        [
            {},
            {**MEDIA_TYPES, "references/absent": "text/plain"},
            {**MEDIA_TYPES, "CRAFT.md": "text/plain"},
            {**MEDIA_TYPES, "CRAFT.md": "text/markdown; charset=utf-8"},
        ],
    )
    def test_rejects_missing_extra_or_invalid_media_types(self, inputs: RevisionFiles, media_types: dict) -> None:
        """Require exact declarations satisfying manifest and format rules."""
        with pytest.raises(InvalidDataError):
            build_revision(inputs, media_types=media_types)

    @pytest.mark.parametrize("path", ["CRAFT.md"])
    def test_rejects_missing_required_files(self, inputs: RevisionFiles, path: str) -> None:
        """Require the native metadata and content entrypoint."""
        files = RevisionFiles(tuple(file for file in inputs.files if file.path != path))

        with pytest.raises(InvalidDataError):
            build_revision(files, media_types={key: value for key, value in MEDIA_TYPES.items() if key != path})

    def test_rejects_invalid_content(self) -> None:
        """Matching hashes do not permit invalid Craft frontmatter."""
        files = RevisionFiles((File("CRAFT.md", b"no frontmatter"),))

        with pytest.raises(InvalidDataError) as error:
            build_revision(files, media_types=MEDIA_TYPES)
        assert error.value.path == "CRAFT.md"

    def test_rejects_executable_metadata(self, inputs: RevisionFiles) -> None:
        """Metadata must remain non-executable even when supplied explicitly."""
        files = RevisionFiles((replace(inputs.get("CRAFT.md"), executable=True),))

        with pytest.raises(InvalidDataError):
            build_revision(files, media_types=MEDIA_TYPES)

    @pytest.mark.parametrize("file", [File("references/data", bytearray(b"x")), File("references/data", b"x", 1)])
    def test_rejects_coercible_file_properties(self, inputs: RevisionFiles, file: File) -> None:
        """Mutable bytes and integer modes must not become verified file values."""
        with pytest.raises(InvalidDataError) as error:
            build_revision(
                RevisionFiles((*inputs.files, file)),
                media_types={**MEDIA_TYPES, file.path: "application/octet-stream"},
            )
        assert error.value.path == file.path

    def test_rejects_oversized_file(self, inputs: RevisionFiles) -> None:
        """Reject a payload one byte above the per-file limit."""
        files = RevisionFiles((*inputs.files, File("references/data", b"x" * (MAX_FILE_BYTES + 1))))

        with pytest.raises(InvalidDataError):
            build_revision(files, media_types={**MEDIA_TYPES, "references/data": "application/octet-stream"})

    def test_rejects_oversized_bundle(self, inputs: RevisionFiles) -> None:
        """Individually valid files cannot exceed the combined byte limit."""
        remaining = MAX_BUNDLE_BYTES - MAX_FILE_BYTES - sum(len(file.content) for file in inputs.files)
        files = RevisionFiles(
            (
                *inputs.files,
                File("references/first", b"x" * MAX_FILE_BYTES),
                File("references/second", b"y" * (remaining + 1)),
            )
        )

        with pytest.raises(InvalidDataError):
            build_revision(
                files,
                media_types={
                    **MEDIA_TYPES,
                    "references/first": "application/octet-stream",
                    "references/second": "text/plain",
                },
            )

    def test_rejects_oversized_manifest(self, inputs: RevisionFiles) -> None:
        """Small files cannot bypass the manifest byte limit."""
        extra = tuple(File(f"references/{i:04d}", b"") for i in range(600))

        with pytest.raises(InvalidDataError) as error:
            build_revision(
                RevisionFiles((*inputs.files, *extra)),
                media_types={**MEDIA_TYPES, **dict.fromkeys((f.path for f in extra), "application/octet-stream")},
            )
        assert error.value.path == "craft_manifest.json"
