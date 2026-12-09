"""Inspector preparation and update examples preserve native Craft documents."""

import json

from csp_sdk.backend import FetchResult
from csp_sdk.model import encode_index
from csp_sdk.model.craft_document import split_craft_document
from csp_sdk.model.identity import CraftUri, StoreUri, UserUri
from csp_sdk.model.metadata import parse_craft_document
from csp_sdk.model.revision import File, RevisionFiles, digest
from csp_sdk.rpc._requests import Publish, Update
from csp_sdk.testing.rpc import encode_files

from csp_inspector.examples import build_examples
from csp_inspector.revisions import prepare_files

IDENTITY = "craft_4z3gq4mysx9j79mr9dby5grfgq"
STAMP = "2026-09-21T13:07:00.000Z"
RELATED_URI = "csp+https://github.com/unavailable/related-store#craft_48m7ma64yc8zsag09zsd2xr2gf"


def native_files() -> list[dict[str, str]]:
    """Prepare a complete native document and a binary supporting attachment."""
    metadata = {
        "csp_spec": "0.19.0",
        "id": IDENTITY,
        "name": "retry-helper",
        "description": "Bound retries",
        "kinds": ["procedure"],
        "applicability_contexts": ["Transient failures"],
        "related_crafts": [{"uri": RELATED_URI}],
        "provenance": [
            {
                "action": "created",
                "at": STAMP,
                "by": "github.com/alice",
                "environment": {"csp.client.name": "sdk", "csp.client.version": "0.1.0"},
            }
        ],
    }
    raw = b"---\r\n" + json.dumps(metadata).encode() + b"\r\n---\r\nKeep this body.\r\n"
    return encode_files(
        RevisionFiles(
            (
                File("CRAFT.md", raw),
                File("skills/helper.skill", b"\x00\xff"),
                File("references/notes.txt", b"Notes\r\n"),
            )
        )
    )


def verified_files(prepared: dict[str, object]) -> RevisionFiles:
    """Generate a revision from the prepared publication request."""
    return (
        Publish.model_validate({"craft_uri": f"csp+demo://example/store#{IDENTITY}", **prepared}).revision.build().files
    )


def test_prepare_native_files() -> None:
    """Prepare a canonical revision while preserving Markdown and supporting bytes."""
    original = native_files()
    files = verified_files(prepare_files({"files": original}))
    original_header, original_body, _ = split_craft_document(original[0]["text"].encode())
    document = files.get("CRAFT.md").content
    assert document.startswith(b"---\n")
    assert parse_craft_document(document).document() == json.loads(original_header)
    assert split_craft_document(document)[1] == original_body
    assert files.get("skills/helper.skill").content == b"\x00\xff"
    assert files.get("references/notes.txt").content == b"Notes\r\n"
    manifest = json.loads(files.get("craft_manifest.json").content)
    assert set(manifest["craft_document"]) == {"sha256", "size"}
    assert manifest["assets"]["references/notes.txt"]["media_type"] == "text/plain"
    assert manifest["assets"]["skills/helper.skill"]["media_type"] == "application/octet-stream"


def test_native_live_update_preserves_body_and_supporting_files() -> None:
    """An explicit update example appends provenance while preserving the knowledge body."""
    original = verified_files(prepare_files({"files": native_files()}))
    selected = digest(original.get("craft_manifest.json").content)
    store = StoreUri("csp+demo://example/store")
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": IDENTITY,
            "default_revision_digest": selected,
            "updated_at": STAMP,
            "revisions": {selected: {"published_at": STAMP, "by": "github.com/alice"}},
        },
        store,
    )
    live = FetchResult(CraftUri(store, IDENTITY), index, original)
    examples = build_examples(
        {"crafts/update": (), "crafts/assets/fetch": ()}, live=live, by=UserUri("github.com/alice")
    )
    update = examples["crafts/update"]
    fetch_file = examples["crafts/assets/fetch"]
    assert isinstance(update, dict)
    assert isinstance(fetch_file, dict)
    updated = Update.model_validate(update).revision.build().files
    assert parse_craft_document(updated.get("CRAFT.md").content).document()["related_crafts"] == [{"uri": RELATED_URI}]
    assert (
        split_craft_document(updated.get("CRAFT.md").content)[1]
        == split_craft_document(original.get("CRAFT.md").content)[1]
    )
    assert updated.get("skills/helper.skill") == original.get("skills/helper.skill")
    assert fetch_file["path"] == "skills/helper.skill"
    assert json.loads(updated.get("craft_manifest.json").content) != json.loads(
        original.get("craft_manifest.json").content
    )


def test_prepare_preserves_structured_funding() -> None:
    """Prepare multi-destination support metadata without changing the body or links."""
    original = native_files()
    raw = original[0]["text"]
    header, body, _ = split_craft_document(raw.encode())
    metadata = json.loads(header)
    funding = [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}]
    metadata["funding"] = funding
    authored = "---\r\n" + json.dumps(metadata) + "\r\n---\r\n" + body
    original[0]["text"] = authored
    files = verified_files(prepare_files({"files": original}))
    document = files.get("CRAFT.md").content
    assert split_craft_document(document)[1] == body
    assert parse_craft_document(document).document()["funding"] == funding
