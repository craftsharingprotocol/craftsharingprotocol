"""Completing an authored CRAFT.md with the identity and provenance a new Craft needs."""

import pytest
import yaml
from helpers import ID

from csp_sdk.model import UserUri
from csp_sdk.model.craft_document import complete_craft_document, split_craft_document
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.metadata import parse_metadata

BY = UserUri("local/0123456789ab")
AT = "2026-11-04T12:00:00.000Z"
VERSION = "0.14.0"
FIELDS = (
    "name: api-clients__retry-with-backoff\n"
    "description: Exponential backoff with jitter for transient API failures.\n"
    "kinds: [procedure]\n"
    "applicability_contexts:\n"
    "  - An API client receives HTTP 429 and must keep request traffic bounded.\n"
)
BODY = "# Retry with backoff\n\nWait longer after each failure. Ünïcode stays.\r\n"


def _authored(fields: str = FIELDS, body: str = BODY) -> bytes:
    return f"---\n{fields}---\n{body}".encode()


def _complete(authored: bytes | None = None, client_name: str = "cli") -> bytes:
    return complete_craft_document(
        _authored() if authored is None else authored,
        identity=ID,
        by=BY,
        at=AT,
        environment={"csp.client.name": client_name, "csp.client.version": VERSION},
    )


def test_completed_document_is_valid_metadata() -> None:
    """The result parses as complete Craft metadata."""
    header, _, _ = split_craft_document(_complete())
    metadata = parse_metadata(header)
    assert metadata.id == ID
    assert metadata.name == "api-clients__retry-with-backoff"
    assert metadata.kinds == ("procedure",)


def test_minted_fields_lead_and_authored_fields_are_kept() -> None:
    """csp-spec and id come first, the author's fields follow, and provenance records creation."""
    header, _, _ = split_craft_document(_complete())
    document = yaml.safe_load(header)
    assert list(document)[:2] == ["csp_spec", "id"]
    assert document["csp_spec"] == "0.19.0"
    assert document["id"] == ID
    assert {key: document[key] for key in yaml.safe_load(FIELDS)} == yaml.safe_load(FIELDS)
    assert document["provenance"] == [
        {
            "action": "created",
            "at": AT,
            "by": BY,
            "environment": {"csp.client.name": "cli", "csp.client.version": VERSION},
        }
    ]


@pytest.mark.parametrize("client_name", ["cli", "mcp", "plugin", "sdk", "api"])
def test_every_protocol_client_name_is_accepted(client_name: str) -> None:
    """The caller names its own client and the result still verifies as metadata."""
    header, _, _ = split_craft_document(_complete(client_name=client_name))
    environment = parse_metadata(header).document()["provenance"][0]["environment"]
    assert environment["csp.client.name"] == client_name


def test_timestamp_stays_a_quoted_string() -> None:
    """YAML must not turn the timestamp into a date."""
    header, _, _ = split_craft_document(_complete())
    assert f"at: '{AT}'" in header.decode()


def test_body_bytes_are_kept_exactly() -> None:
    """Line endings and Unicode in the body are untouched."""
    _, body, _ = split_craft_document(_complete())
    assert body == BODY


def test_same_inputs_give_the_same_bytes() -> None:
    """Nothing random or time dependent is added."""
    assert _complete() == _complete()


@pytest.mark.parametrize("line", ['csp_spec: "0.19.0"\n', "id: craft_4z3gq4mysx9j79mr9dby5grfgq\n", "provenance: []\n"])
def test_author_supplied_minted_field_is_rejected(line: str) -> None:
    """An author cannot forge identity, spec version or history."""
    key = line.split(":", 1)[0]
    with pytest.raises(InvalidDataError, match=f"must not set {key}"):
        _complete(_authored(line + FIELDS))


@pytest.mark.parametrize(
    "authored",
    [
        b"# No frontmatter\n",
        _authored(FIELDS + "name: duplicate\n"),
        _authored("kinds: &k [procedure]\nalso: *k\n"),
        _authored("- not\n- a mapping\n"),
    ],
    ids=["missing-frontmatter", "duplicate-key", "anchor", "not-a-mapping"],
)
def test_unparseable_authored_document_is_rejected(authored: bytes) -> None:
    """Documents the SDK cannot parse fail with its own error."""
    with pytest.raises(InvalidDataError):
        _complete(authored)
