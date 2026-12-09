"""Joining frontmatter and body is the exact inverse of splitting a Craft document."""

import yaml

from csp_sdk.model.craft_document import join_craft_document, split_craft_document

FIELDS = {
    "name": "api-clients__retry-with-backoff",
    "description": "Wartezeit nach jedem Fehler verlängern.",
    "kinds": ["procedure"],
}
BODY = "# Retry\r\n\r\nWait longer. Ünïcode stays.\n"


def test_split_returns_the_fields_and_body_that_were_joined() -> None:
    """The frontmatter parses back to the fields and the body is byte for byte the same."""
    header, body, _ = split_craft_document(join_craft_document(FIELDS, BODY))
    assert yaml.safe_load(header) == FIELDS
    assert body == BODY


def test_fields_keep_their_order() -> None:
    """Keys are written in the order given, not sorted."""
    header, _, _ = split_craft_document(join_craft_document({"kinds": ["procedure"], "name": "a"}, ""))
    assert list(yaml.safe_load(header)) == ["kinds", "name"]


def test_non_ascii_text_is_written_as_text_not_escapes() -> None:
    """Unicode stays readable in the frontmatter."""
    assert "verlängern" in join_craft_document(FIELDS, BODY).decode()


def test_an_empty_body_is_kept_empty() -> None:
    """A document with no body splits back to an empty body."""
    _, body, _ = split_craft_document(join_craft_document(FIELDS, ""))
    assert body == ""
