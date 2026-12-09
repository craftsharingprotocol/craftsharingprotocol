"""Offline authoring checks share the published Craft rules."""

import pytest
import yaml
from helpers import valid_metadata

from csp_sdk.model import parse_craft_document
from csp_sdk.model.errors import InvalidDataError


def test_draft_document_needs_no_manifest() -> None:
    """Accept a complete authoring document without store or integrity state."""
    raw = b"---\n" + yaml.safe_dump(valid_metadata()).encode() + b"---\nRetry carefully."
    assert parse_craft_document(raw).name == "retry-helper"


def test_draft_tokens_use_the_same_declarations_as_revisions() -> None:
    """Ignore unrelated templates and reject undeclared csp_pref tokens."""
    raw = b"---\n" + yaml.safe_dump(valid_metadata()).encode() + b"---\n{{other.template}}"
    assert parse_craft_document(raw).id == valid_metadata()["id"]
    with pytest.raises(InvalidDataError, match="undeclared preference token"):
        parse_craft_document(raw + b" {{csp_pref.gateway}}")
