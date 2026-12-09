"""Optional applicability contexts across metadata, catalogs, and search."""

import pytest
import yaml
from helpers import STORE, build_revision, response, valid_metadata

from csp_sdk.backend import SearchQuery, SearchRequest
from csp_sdk.model import encode_index, parse_metadata
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import catalog_entry, verify_revision
from csp_sdk.toolbox.literal_search import LiteralSearch


def without_contexts() -> dict:
    """Return valid metadata that omits applicability contexts."""
    metadata = valid_metadata()
    del metadata["applicability_contexts"]
    return metadata


def test_metadata_without_applicability_contexts_parses() -> None:
    """Metadata without applicability contexts is valid and projects None."""
    assert parse_metadata(yaml.safe_dump(without_contexts()).encode()).applicability_contexts is None


@pytest.mark.parametrize("value", [[], None])
def test_present_applicability_contexts_still_need_an_entry(value: object) -> None:
    """An empty or null applicability context list is invalid."""
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump({**valid_metadata(), "applicability_contexts": value}).encode())


def test_catalog_entry_omits_absent_applicability_contexts() -> None:
    """Catalog entries omit absent contexts, and metadata search still matches the name."""
    files, selected = build_revision(without_contexts())
    revision = verify_revision(files, selected)
    document = response().index.document()
    document["revisions"] = {selected: document["revisions"][document["default_revision_digest"]]}
    document["default_revision_digest"] = selected
    entry = parse_summary(dump(catalog_entry(str(STORE), encode_index(document, STORE), revision)))
    assert "applicability_contexts" not in load(entry.raw, "catalog entry")
    name = revision.metadata.name
    hit, _ = LiteralSearch(SearchRequest(query=SearchQuery(name), target="metadata")).scan(entry)
    assert hit is not None
