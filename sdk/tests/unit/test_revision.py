"""Complete bundle integrity, membership, path, and evidence validation."""

import hashlib
import json
import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import build_revision, valid_metadata
from hypothesis import example, given
from hypothesis import strategies as st

from csp_sdk.model.documents import dump
from csp_sdk.model.errors import IntegrityError, InvalidDataError, UnsupportedSpecVersionError
from csp_sdk.model.revision import File, RevisionFiles, inspect_manifest, verify_metadata, verify_revision
from csp_sdk.model.revision import build_revision as build_sdk_revision


class TestRevisionAcceptance:
    """Complete revisions with independently verifiable bytes and metadata."""

    @pytest.mark.property
    @given(
        name=st.text(
            st.characters(
                min_codepoint=32, exclude_categories=("Cc", "Cf", "Cs", "Zl", "Zp"), exclude_characters='/\\<>:"|?*'
            ),
            min_size=1,
            max_size=16,
        ),
        payload=st.binary(max_size=64),
    )
    @example(name="e\u0301", payload=b"\x00\xff")
    def test_revision_preserves_normalized_unicode_paths(self, name: str, payload: bytes) -> None:
        """Preserve normalized generated paths and their exact payload bytes."""
        path = "references/artifact-" + unicodedata.normalize("NFC", name) + ".txt"
        bundle, expected = build_revision(extra=[File(path, payload)])

        result = verify_revision(bundle, expected)

        assert result.files.get(path).content == payload
        assert {file.path for file in result.files.files} == {
            "CRAFT.md",
            "craft_manifest.json",
            path,
        }

    def test_reference_revision_has_known_digest_and_metadata(self) -> None:
        """Verify a fixed bundle independently of the SDK and test builders."""
        root = Path(__file__).parents[1] / "fixtures/reference-revision"
        bundle = RevisionFiles(
            tuple(
                File(path, (root / path).read_bytes())
                for path in ("CRAFT.md", "craft_manifest.json", "references/first-craft-signals.csv")
            )
        )
        expected = "sha256:c942a6401187adf17a7de4302f358ca9293718fcdbb4ef00e598aead27e19d1c"

        result = verify_revision(bundle, expected)

        assert result.digest == expected
        assert result.metadata.document() == {
            "csp_spec": "0.19.0",
            "id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
            "name": "retry-helper",
            "description": "Bound retries",
            "kinds": ["procedure"],
            "applicability_contexts": ["Transient failures"],
            "provenance": [
                {
                    "action": "created",
                    "at": "2026-09-21T13:07:00.000Z",
                    "by": "github.com/alice",
                    "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
                }
            ],
        }

    def test_complete_verification_and_exact_bytes(self, revision: tuple[RevisionFiles, str]) -> None:
        """Retain exact revision files and a separate frontmatter projection."""
        bundle, expected = revision
        result = verify_revision(bundle, expected)
        assert result.files.files == bundle.files
        assert result.metadata.authors == ("github.com/alice",)
        assert result.metadata.raw == dump(valid_metadata())

    def test_new_manifest_uses_utf16_key_order_independent_of_input_order(self) -> None:
        """Use JCS ordering where Unicode code point order would differ."""
        supplementary = "references/\U00010000.txt"
        bmp = "references/\ue000.txt"
        bundle, _ = build_revision()
        document = bundle.get("CRAFT.md")
        files = (document, File(bmp, b"BMP"), File(supplementary, b"supplementary"))
        media_types = {file.path: "text/plain" for file in files} | {document.path: "text/markdown"}

        first = build_sdk_revision(RevisionFiles(files), media_types=media_types)
        second = build_sdk_revision(RevisionFiles(files[::-1]), media_types=media_types)
        raw = first.files.get("craft_manifest.json").content

        assert raw.index(supplementary.encode()) < raw.index(bmp.encode())
        assert first.digest == second.digest
        assert raw == second.files.get("craft_manifest.json").content

    def test_manifest_whitespace_changes_identity(self, revision: tuple[RevisionFiles, str]) -> None:
        """Hash original manifest bytes even when only JSON whitespace changes."""
        bundle, expected = revision
        manifest = bundle.get("craft_manifest.json")
        raw = manifest.content + b"\n"
        new = "sha256:" + hashlib.sha256(raw).hexdigest()
        changed = RevisionFiles(tuple(replace(f, content=raw) if f.path == manifest.path else f for f in bundle.files))
        assert new != expected
        assert verify_revision(changed, new).digest == new


class TestRevisionRejection:
    """Failures in bundle membership, integrity, paths, and manifest entries."""

    @pytest.mark.property
    @given(
        name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", max_size=16),
        accent=st.sampled_from(["é", "ñ", "Å", "ü", "Ḋ"]),
    )
    def test_revision_rejects_non_normalized_unicode_paths(self, name: str, accent: str) -> None:
        """Reject decomposed Unicode paths before interpreting file content."""
        path = "references/" + unicodedata.normalize("NFD", name + accent)
        bundle, expected = build_revision(extra=[File(path, b"data")])

        with pytest.raises(InvalidDataError) as error:
            verify_revision(bundle, expected)
        assert error.value.path == path

    @pytest.mark.parametrize(
        "path",
        [
            "../secret",
            "/secret",
            "references//x",
            "references/./x",
            "references/../x",
            "references/x\\y",
            "references/x\x01",
            "references/e\u0301",
            "CRAFT.yml",
            "CRAFT.md/x",
        ],
    )
    def test_unsafe_paths(self, path: str) -> None:
        """Reject traversal, ambiguous separators, normalization differences, and path collisions."""
        bundle, expected = build_revision(extra=[File(path, b"x")])
        with pytest.raises(InvalidDataError):
            verify_revision(bundle, expected)

    def test_revision_rejects_unlisted_file(self, revision: tuple[RevisionFiles, str]) -> None:
        """Require every supplied file to appear in the manifest."""
        bundle, expected = revision
        changed = RevisionFiles((*bundle.files, File("extra", b"x")))
        with pytest.raises(IntegrityError) as error:
            verify_revision(changed, expected)
        assert error.value.path == "craft_manifest.json"
        assert error.value.code == "membership_mismatch"

    def test_revision_rejects_missing_content(self, revision: tuple[RevisionFiles, str]) -> None:
        """Require complete membership even when the missing file is not metadata."""
        bundle, expected = revision
        partial = RevisionFiles(tuple(f for f in bundle.files if f.path != "CRAFT.md"))
        with pytest.raises(IntegrityError) as error:
            verify_revision(partial, expected)
        assert error.value.path == "craft_manifest.json"
        assert error.value.code == "membership_mismatch"

    def test_revision_rejects_duplicate_file(self, revision: tuple[RevisionFiles, str]) -> None:
        """Reject ambiguous duplicate paths before interpreting their content."""
        bundle, expected = revision
        changed = RevisionFiles((*bundle.files, bundle.get("CRAFT.md")))
        with pytest.raises(InvalidDataError) as error:
            verify_revision(changed, expected)
        assert error.value.path == "CRAFT.md"

    def test_revision_rejects_same_size_content_tampering(self, revision: tuple[RevisionFiles, str]) -> None:
        """Detect altered content even when the declared byte count still matches."""
        bundle, expected = revision
        skill = bundle.get("CRAFT.md")
        tampered = skill.content.replace(b"Retry carefully.", b"Retry carelessly")
        assert tampered != skill.content
        assert len(tampered) == len(skill.content)
        changed = RevisionFiles(
            tuple(replace(f, content=tampered) if f.path == skill.path else f for f in bundle.files)
        )
        with pytest.raises(IntegrityError) as error:
            verify_revision(changed, expected)
        assert error.value.path == skill.path
        assert error.value.code == "file_mismatch"

    def test_revision_rejects_incorrect_declared_size(self) -> None:
        """Check the declared byte count independently of the content hash."""
        bundle, expected = build_revision(
            manifest_patch=lambda m: m["craft_document"].update(size=m["craft_document"]["size"] + 1)
        )
        with pytest.raises(IntegrityError) as error:
            verify_revision(bundle, expected)
        assert error.value.path == "CRAFT.md"
        assert error.value.code == "file_mismatch"

    def test_revision_rejects_executable_state_mismatch(self) -> None:
        """Check executable state independently of file bytes and hashes."""
        script = File("references/run.sh", b"exit 0\n", executable=True)
        bundle, expected = build_revision(extra=[script])
        changed = RevisionFiles(
            tuple(replace(f, executable=False) if f.path == script.path else f for f in bundle.files)
        )
        with pytest.raises(IntegrityError) as error:
            verify_revision(changed, expected)
        assert error.value.path == script.path
        assert error.value.code == "file_mismatch"

    def test_revision_rejects_manifest_bytes_for_another_digest(self, revision: tuple[RevisionFiles, str]) -> None:
        """Bind verification to the selected manifest digest."""
        bundle, expected = revision
        manifest = bundle.get("craft_manifest.json")
        changed = RevisionFiles(
            tuple(replace(f, content=f.content + b" ") if f.path == manifest.path else f for f in bundle.files)
        )
        with pytest.raises(IntegrityError) as error:
            verify_revision(changed, expected)
        assert error.value.path == manifest.path
        assert error.value.code == "manifest_digest_mismatch"

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("size", True),
            ("media_type", "application/yaml; charset=utf-8"),
            ("media_type", "text/plain"),
            ("executable", True),
            ("extra", 1),
        ],
    )
    def test_manifest_profile(self, key: str, value: object) -> None:
        """Reject malformed or unsupported manifest entry properties."""
        bundle, expected = build_revision(manifest_patch=lambda m: m["craft_document"].update({key: value}))
        with pytest.raises(InvalidDataError):
            verify_revision(bundle, expected)

    @pytest.mark.parametrize("reference", ["references/missing", "artifacts/missing", "references/../secret"])
    def test_evidence_requires_listed_content(self, reference: str) -> None:
        """Require local evidence references to resolve to declared content files."""
        data = valid_metadata()
        data["evidence"] = [
            {
                "summary": "Result",
                "references": [{"type": "file", "value": reference}],
                "allowed_audience": {"scope": "public"},
            }
        ]
        with pytest.raises(InvalidDataError):
            verify_revision(*build_revision(data))

    def test_revision_rejects_missing_manifest(self, revision: tuple[RevisionFiles, str]) -> None:
        """Identify a missing required manifest as an integrity failure."""
        bundle, expected = revision
        partial = RevisionFiles(tuple(file for file in bundle.files if file.path != "craft_manifest.json"))

        with pytest.raises(IntegrityError) as error:
            verify_revision(partial, expected)
        assert error.value.code == "missing_file"
        assert error.value.path == "craft_manifest.json"

    @pytest.mark.parametrize(
        ("content", "code"),
        [
            pytest.param(b"---\nname: [\n---\n", "invalid_document", id="malformed-frontmatter"),
            pytest.param(b"---\nname: retry-helper\n", "invalid_document", id="missing-closing-delimiter"),
            pytest.param(
                b"---\nname: retry-helper\ndescription: Bound retries\n---\n\xff",
                "invalid_document",
                id="invalid_utf8",
            ),
        ],
    )
    def test_skill_failure_preserves_bundle_location(self, content: bytes, code: str) -> None:
        """Locate malformed frontmatter within an otherwise verified bundle."""
        bundle, _ = build_revision()
        files = {file.path: file for file in bundle.files}
        manifest = json.loads(files["craft_manifest.json"].content)
        manifest["craft_document"].update(size=len(content), sha256=hashlib.sha256(content).hexdigest())
        raw = json.dumps(manifest).encode()
        files["craft_manifest.json"] = File("craft_manifest.json", raw)
        files["CRAFT.md"] = File("CRAFT.md", content)
        changed = RevisionFiles(tuple(files.values()))
        expected = "sha256:" + hashlib.sha256(raw).hexdigest()

        with pytest.raises(InvalidDataError) as error:
            verify_revision(changed, expected)
        assert error.value.path == "CRAFT.md"
        assert error.value.code == code
        assert error.value.detail
        assert error.value.__cause__ is not None
        assert not isinstance(error.value.__cause__, InvalidDataError)


class TestManifestAcceptance:
    """Inclusive manifest byte and declared file size boundaries."""

    def test_manifest_at_byte_limit(self, revision: tuple[RevisionFiles, str]) -> None:
        """Accept a manifest at the inclusive document byte limit."""
        bundle, _ = revision
        raw = bundle.get("craft_manifest.json").content.ljust(65536, b" ")
        expected = "sha256:" + hashlib.sha256(raw).hexdigest()

        result = inspect_manifest(File("craft_manifest.json", raw), expected)

        assert result.digest == expected
        assert set(result.files) == {"CRAFT.md"}

    @pytest.mark.parametrize("size", [pytest.param(0, id="empty-file"), pytest.param(16777216, id="maximum-file")])
    def test_declared_content_size_at_limit(self, size: int) -> None:
        """Accept empty files and the maximum supported declared size."""
        bundle, expected = build_revision(manifest_patch=lambda m: m["craft_document"].update(size=size))

        result = inspect_manifest(bundle.get("craft_manifest.json"), expected)

        assert result.files["CRAFT.md"].size == size


class TestManifestRejection:
    """Manifest byte and declared file sizes outside the supported bounds."""

    @pytest.mark.parametrize("matching_digest", [False, True])
    def test_future_version_requires_correct_manifest_digest(
        self, revision: tuple[RevisionFiles, str], *, matching_digest: bool
    ) -> None:
        """Untrusted version bytes cannot replace an integrity failure with an upgrade request."""
        bundle, expected = revision
        manifest = bundle.get("craft_manifest.json")
        raw = manifest.content.replace(b"0.19.0", b"1.0.0")
        assert raw != manifest.content
        if matching_digest:
            expected = "sha256:" + hashlib.sha256(raw).hexdigest()
        category = UnsupportedSpecVersionError if matching_digest else IntegrityError
        with pytest.raises(category) as error:
            inspect_manifest(replace(manifest, content=raw), expected)
        assert error.value.code == ("unsupported_spec_version" if matching_digest else "manifest_digest_mismatch")
        assert error.value.resource is not None
        assert error.value.resource.kind == "craft_manifest"

    def test_manifest_one_byte_over_limit(self, revision: tuple[RevisionFiles, str]) -> None:
        """Reject oversized manifests even when their digest is correct."""
        bundle, _ = revision
        raw = bundle.get("craft_manifest.json").content.ljust(65537, b" ")
        expected = "sha256:" + hashlib.sha256(raw).hexdigest()

        with pytest.raises(InvalidDataError) as error:
            inspect_manifest(File("craft_manifest.json", raw), expected)
        assert error.value.path == "craft_manifest.json"

    @pytest.mark.parametrize(
        "size", [pytest.param(-1, id="negative-size"), pytest.param(16777217, id="one-byte-over-maximum")]
    )
    def test_declared_content_size_outside_limits(self, size: int) -> None:
        """Reject declared sizes immediately outside each supported boundary."""
        bundle, expected = build_revision(manifest_patch=lambda m: m["craft_document"].update(size=size))

        with pytest.raises(InvalidDataError) as error:
            inspect_manifest(bundle.get("craft_manifest.json"), expected)
        assert error.value.path == "craft_manifest.json"

    def test_malformed_json_preserves_parser_diagnostics(self, revision: tuple[RevisionFiles, str]) -> None:
        """Keep manifest parse failures located and chained to the JSON parser."""
        bundle, expected = revision
        malformed = replace(bundle.get("craft_manifest.json"), content=bundle.get("craft_manifest.json").content[:-1])

        with pytest.raises(InvalidDataError) as error:
            inspect_manifest(malformed, expected)
        assert error.value.path == "craft_manifest.json"
        assert error.value.code == "invalid_document"
        assert isinstance(error.value.__cause__, json.JSONDecodeError)
        assert error.value.detail == str(error.value.__cause__)


class TestMetadataDiscovery:
    """Metadata verification without fetching the complete revision."""

    def test_metadata_discovery_does_not_require_supporting_files(self) -> None:
        """Verify metadata using the full entrypoint without fetching supporting files."""
        bundle, expected = build_revision(extra=(File("references/details.md", b"Reference"),))
        partial = RevisionFiles(tuple(f for f in bundle.files if f.path != "references/details.md"))
        manifest = inspect_manifest(partial.get("craft_manifest.json"), expected)
        result = verify_metadata(partial.get("CRAFT.md"), manifest)
        assert result.digest == expected
        assert result.metadata.document() == valid_metadata()

    def test_metadata_discovery_rejects_same_size_metadata_tampering(self, revision: tuple[RevisionFiles, str]) -> None:
        """Check metadata hashes even when tampering preserves the byte count."""
        bundle, expected = revision
        manifest = inspect_manifest(bundle.get("craft_manifest.json"), expected)
        metadata = bundle.get("CRAFT.md")
        tampered = metadata.content.replace(b"Bound retries", b"Avoid retries")
        assert tampered != metadata.content
        assert len(tampered) == len(metadata.content)
        with pytest.raises(IntegrityError) as error:
            verify_metadata(replace(metadata, content=tampered), manifest)
        assert error.value.path == "CRAFT.md"
