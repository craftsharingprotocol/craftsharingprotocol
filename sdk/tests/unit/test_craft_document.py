"""Native Craft documents retain byte integrity and strict metadata boundaries."""

import hashlib
import json
from dataclasses import replace

import pytest
import yaml
from helpers import ID, STORE, URI, MemoryFileSnapshot, fetch_projection, response, valid_metadata

from csp_sdk.backend import FetchResult
from csp_sdk.backend.search import ContentMatch, SearchQuery, SearchRequest
from csp_sdk.model import encode_index
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, encode_craft_document, split_craft_document
from csp_sdk.model.documents import dump
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.metadata import parse_metadata
from csp_sdk.model.revision import File, RevisionFiles, build_revision, catalog_entry, verify_revision
from csp_sdk.rpc.wire import decode_fetch, project_fetch
from csp_sdk.toolbox.literal_search import LiteralSearch


def document(*, body: str = "Retry carefully.\n", **fields: object) -> bytes:
    """Create an independent Markdown document from valid mutable metadata."""
    data = {**valid_metadata(), **fields}
    return f"---\n{yaml.safe_dump(data)}---\n{body}".encode()


def bundle(raw: bytes, *supporting: File) -> tuple[RevisionFiles, str]:
    """Hash fixture bytes independently of the production manifest builder."""
    files = (File(CRAFT_DOCUMENT_FILENAME, raw), *supporting)
    assets = {
        file.path: {
            "sha256": hashlib.sha256(file.content).hexdigest(),
            "size": len(file.content),
            "media_type": "text/markdown" if file.path.endswith(".md") else "application/octet-stream",
            "executable": file.executable,
        }
        for file in supporting
    }
    manifest = json.dumps(
        {
            "csp_spec": "0.19.0",
            "craft_document": {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
            },
            **({"assets": assets} if assets else {}),
        }
    ).encode()
    return RevisionFiles((*files, File("craft_manifest.json", manifest))), "sha256:" + hashlib.sha256(
        manifest
    ).hexdigest()


def test_document_only_revision() -> None:
    """A minimal native revision needs no supporting file or directory."""
    raw = document()
    files, expected = bundle(raw)
    revision = verify_revision(files, expected)
    assert revision.metadata.raw == dump(valid_metadata())
    assert "format" not in revision.metadata.document()
    assert revision.files == files


def test_native_builder() -> None:
    """Build a manifest binding native metadata and opaque supporting attachments."""
    files = RevisionFiles((File(CRAFT_DOCUMENT_FILENAME, document()), File("skills/helper.skill", b"\x00\xff")))
    revision = build_revision(
        files,
        media_types={CRAFT_DOCUMENT_FILENAME: "text/markdown", "skills/helper.skill": "application/octet-stream"},
    )
    assert verify_revision(revision.files, revision.digest) == revision


def test_metadata_parser_requires_extracted_frontmatter() -> None:
    """A complete Craft document belongs to revision parsing, not the YAML metadata parser."""
    with pytest.raises(InvalidDataError):
        parse_metadata(document())


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_document_preserves_line_endings(newline: str) -> None:
    """Frontmatter delimiters and line offsets honor both supported newline forms."""
    raw = document(body="First.\nSecond.\n").replace(b"\n", newline.encode())
    header, body, first_line = split_craft_document(raw)
    assert body == f"First.{newline}Second.{newline}"
    assert first_line == raw[: raw.index(b"First.")].count(b"\n") + 1
    assert parse_metadata(header).document() == yaml.safe_load(header)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_closing_delimiter_requires_newline(newline: bytes) -> None:
    """An empty body still requires a complete closing delimiter line."""
    raw = document(body="").replace(b"\n", newline)
    assert parse_metadata(split_craft_document(raw)[0]).name == "retry-helper"
    with pytest.raises(InvalidDataError, match="missing closing"):
        split_craft_document(raw.removesuffix(newline))


@pytest.mark.parametrize(
    "raw",
    [
        b"No frontmatter",
        b"---\nid: missing-close\n",
        document(body="").removesuffix(b"\n") + b"\r",
        b"\xef\xbb\xbf---\n---\n",
        b"---\n---\n\xff",
        document().replace(b"name: retry-helper", b"name: retry-helper\nname: retry-helper"),
        document().replace(b"name: retry-helper", b"name: &name retry-helper"),
        document().replace(b"name: retry-helper", b"name: !unsafe retry-helper"),
        document(name=None),
        b"---\n" + b"#" * 65_537 + b"\n---\n",
    ],
)
def test_invalid_document(raw: bytes) -> None:
    """Reject malformed, ambiguous, oversized, or unsafe frontmatter and non-UTF-8 bodies."""
    with pytest.raises(InvalidDataError) as error:
        verify_revision(*bundle(raw))
    assert error.value.path == CRAFT_DOCUMENT_FILENAME


@pytest.mark.parametrize("path", ["helper.skill", "craft.yml", "SKILL.md", "craft_index.json", "craft.md"])
def test_root_supporting_files_rejected(path: str) -> None:
    """Only the entrypoint and manifest may be files at the revision root."""
    files, expected = bundle(document(), File(path, b"attachment"))
    with pytest.raises(InvalidDataError):
        verify_revision(files, expected)


@pytest.mark.parametrize("format_value", ["markdown", "agent-skill", "example.com/custom"])
def test_native_accepts_obsolete_format_field_as_unknown(format_value: str) -> None:
    """An obsolete format selector is an unknown top-level field: verified, kept, and not known metadata."""
    files, expected = bundle(document(format=format_value))
    revision = verify_revision(files, expected)
    assert revision.metadata.unknown_fields == ("format",)
    assert revision.metadata.document()["format"] == format_value
    assert "format" not in revision.metadata.known_document()


def test_native_rejects_undeclared_preference() -> None:
    """Preferences in the Markdown body require frontmatter declarations."""
    files, expected = bundle(document(body="Use {{csp_pref.gateway}}."))
    with pytest.raises(InvalidDataError, match="undeclared preference token"):
        verify_revision(files, expected)


@pytest.mark.parametrize("folder", ["tests", "content", "artifacts"])
def test_native_supporting_evidence(folder: str) -> None:
    """Evidence may name verified files in any author-chosen folder."""
    path = f"{folder}/result.json"
    raw = document(evidence=[{"summary": "Validation", "references": [{"type": "file", "value": path}]}])
    files, expected = bundle(raw, File(path, b"{}"))
    assert verify_revision(files, expected).metadata.document()["evidence"]
    missing, expected = bundle(raw)
    with pytest.raises(InvalidDataError, match="must name a listed asset"):
        verify_revision(missing, expected)


def test_native_detects_frontmatter_and_body_tampering() -> None:
    """The same immutable file record binds both structured metadata and knowledge."""
    raw = document()
    files, expected = bundle(raw)
    for before, after in [(b"Bound retries", b"Wrong retries"), (b"carefully", b"careless!")]:
        changed = RevisionFiles(
            tuple(
                replace(file, content=raw.replace(before, after)) if file.path == CRAFT_DOCUMENT_FILENAME else file
                for file in files.files
            )
        )
        with pytest.raises(IntegrityError):
            verify_revision(changed, expected)


def test_native_default_entrypoint() -> None:
    """Consumers select the native container from its verified manifest."""
    files, expected = bundle(document())
    assert verify_revision(files, expected).files.get(CRAFT_DOCUMENT_FILENAME).content == document()


def test_legacy_revision_profile_is_rejected() -> None:
    """The former metadata-and-skill layout cannot substitute for CRAFT.md."""
    metadata = yaml.safe_dump({**valid_metadata(), "format": "agent-skill"}).encode()
    skill = b"---\nname: retry-helper\ndescription: Bound retries\n---\nRetry carefully.\n"
    files = (File("craft.yml", metadata), File("content/SKILL.md", skill))
    manifest = {
        "csp_spec": "0.19.0",
        "files": {
            file.path: {
                "sha256": hashlib.sha256(file.content).hexdigest(),
                "size": len(file.content),
                "media_type": "application/yaml" if file.path == "craft.yml" else "text/markdown",
                "executable": False,
            }
            for file in files
        },
    }
    raw = json.dumps(manifest).encode()
    expected = "sha256:" + hashlib.sha256(raw).hexdigest()
    legacy = RevisionFiles((*files, File("craft_manifest.json", raw)))
    with pytest.raises(InvalidDataError, match="craft_document"):
        verify_revision(legacy, expected)


def test_frontmatter_byte_boundary() -> None:
    """The metadata limit applies to exact header bytes independently of the body."""
    header, body, _ = split_craft_document(document())
    padding = b"#" + b"x" * (65_536 - len(header) - 2) + b"\n"
    raw = b"---\n" + header + padding + b"---\n" + body.encode()
    assert verify_revision(*bundle(raw)).metadata.id == ID
    with pytest.raises(InvalidDataError, match="frontmatter exceeds limit"):
        verify_revision(*bundle(raw.replace(padding, b"#" + padding)))


@pytest.mark.parametrize("body", ["x" * 65_537, "\n" * 65_537], ids=["long-line", "many-lines"])
def test_markdown_body_can_exceed_metadata_limit(body: str) -> None:
    """Long knowledge bodies remain valid while metadata stays bounded."""
    files, expected = bundle(document(body=body))
    assert verify_revision(files, expected).metadata.id == ID


def native_fetch() -> FetchResult:
    """Bind native files to independently generated current publication state."""
    original = response()
    raw = encode_craft_document(fetch_projection(original)["craft"]["revision"]["metadata"], "First.\nBound retries.\n")
    revision = build_revision(
        RevisionFiles((File(CRAFT_DOCUMENT_FILENAME, raw), File("references/extra.md", b"Supporting text"))),
        media_types={CRAFT_DOCUMENT_FILENAME: "text/markdown", "references/extra.md": "text/markdown"},
    )
    files, selected = revision.files, revision.digest
    index = original.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    return replace(original, files=files, index=encode_index(index, STORE))


def test_native_rpc_roundtrip_and_projection_tampering() -> None:
    """Fetch pins every exact file and compares the complete document with its projection."""
    result = native_fetch()
    projection = project_fetch(result)
    assert set(projection["craft"]["revision"]["content"]) == {"text"}
    manifest = projection["craft"]["revision"]["manifest"]
    assert set(manifest["craft_document"]) == {"sha256", "size"}
    assert set(manifest["assets"]) == {"references/extra.md"}
    assert projection["craft"]["revision"]["content"]["text"] == "First.\nBound retries.\n"
    recovered = decode_fetch(projection, URI, lambda _uri, path: result.files.get(path))
    assert recovered.index == result.index
    assert {file.path: file for file in recovered.files.files} == {file.path: file for file in result.files.files}
    projection["craft"]["revision"]["content"]["text"] += "Tampered projection"
    with pytest.raises((InvalidDataError, IntegrityError)):
        decode_fetch(projection, URI, lambda _uri, path: result.files.get(path))


def test_native_search_excludes_frontmatter_and_preserves_line_numbers() -> None:
    """Content search returns source body lines and arbitrary supporting folders."""
    result = native_fetch()
    revision = verify_revision(result.files, result.index.default_revision_digest)
    entry = parse_summary(json.dumps(catalog_entry(str(STORE), result.index, revision)).encode())
    _, _, first_line = split_craft_document(result.files.get(CRAFT_DOCUMENT_FILENAME).content)
    hit, skipped = LiteralSearch(SearchRequest(query=SearchQuery("Bound retries"), target="content")).scan(
        entry, revision
    )
    assert not skipped
    assert hit is not None
    assert hit.matches == (ContentMatch(CRAFT_DOCUMENT_FILENAME, first_line + 1, first_line + 1, "Bound retries."),)
    absent, _ = LiteralSearch(SearchRequest(query=SearchQuery("Transient failures"), target="content")).scan(
        entry, revision
    )
    assert absent is None
    hit, _ = LiteralSearch(SearchRequest(query=SearchQuery("Supporting text"), target="content")).scan(entry, revision)
    assert hit is not None
    assert hit.matches == (ContentMatch("references/extra.md", 1, 1, "Supporting text"),)


def test_native_file_store_reads_metadata_without_attachments() -> None:
    """Discovery verifies the full CRAFT.md file while leaving supporting files unread."""
    result = native_fetch()
    prefix = f".csp_store/crafts/{ID}/revisions/{result.index.default_revision_digest[7:]}/"
    snapshot = MemoryFileSnapshot(
        {prefix + file.path: replace(file, path=prefix + file.path) for file in result.files.files}
    )
    reader = snapshot.reader()
    metadata = reader.metadata(result.index)
    assert metadata.metadata.raw == dump(valid_metadata())
    assert [path.removeprefix(prefix) for path, _, _ in snapshot.reads] == [
        "craft_manifest.json",
        CRAFT_DOCUMENT_FILENAME,
    ]
    assert (
        reader.revision_file(result.index, result.index.default_revision_digest, "references/extra.md").content
        == b"Supporting text"
    )
