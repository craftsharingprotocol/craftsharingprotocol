"""A backend may limit search to metadata; the binding then advertises and accepts only that target."""

from unittest.mock import Mock

import pytest
from helpers import BackendStub

from csp_sdk.backend import BackendOperations, SearchQuery, SearchRequest, SearchResult, UriPrefixAddressing
from csp_sdk.errors import InvalidParameterError
from csp_sdk.model.catalog import parse_summary
from csp_sdk.model.documents import dump
from csp_sdk.model.identity import StoreUri, new_craft_id
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line
from csp_sdk.toolbox.literal_search import metadata_search

RED = StoreUri("csp+demo://example/red")
BLUE = StoreUri("csp+demo://example/blue")
INVALID_PARAMS = -32602


def summary(store: StoreUri, name: str, identity: str | None = None) -> object:
    """Build one valid catalog summary."""
    craft = identity or new_craft_id()
    return parse_summary(
        dump(
            {
                "id": craft,
                "uri": f"{store}#{craft}",
                "default_revision_name": name,
                "default_revision_digest": "sha256:" + "a" * 64,
                "updated_at": "2026-09-21T13:07:00.000Z",
                "description": "Retry with a bound",
                "authors": ["github.com/alice"],
                "kinds": ["procedure"],
                "default_revision_revoked": False,
            }
        )
    )


def test_metadata_search_scopes_stores_and_rejects_content_targets() -> None:
    """The toolbox helper searches catalog metadata in the requested stores only."""
    entries = [summary(RED, "retry-helper"), summary(BLUE, "backoff")]
    found = metadata_search(entries, SearchRequest(stores=(RED,), query=SearchQuery("bound")))
    assert [hit.craft.uri.store for hit in found.hits] == [RED]
    with pytest.raises(InvalidParameterError):
        metadata_search(entries, SearchRequest(query=SearchQuery("bound"), target="content"))


def call(served: Dispatcher, params: dict) -> dict:
    """Send one crafts/search request."""
    reply = dispatch_line(served, dump({"jsonrpc": "2.0", "id": 1, "method": "crafts/search", "params": params}))
    assert isinstance(reply, dict)
    return reply


@pytest.mark.parametrize("target", ["content", "all"])
def test_metadata_only_backend_rejects_content_targets(target: str) -> None:
    """A backend without content search advertises and accepts only the metadata target."""
    search = Mock(return_value=SearchResult())
    served = Dispatcher(
        BackendStub(
            BackendOperations(fetch=Mock(), resolve=Mock(), search=search, content_search=False),
            UriPrefixAddressing("csp+demo://"),
        )
    )
    method = next(item for item in served.discover()["methods"] if item["name"] == "crafts/search")
    target_schema = next(param["schema"] for param in method["params"] if param["name"] == "target")
    assert target_schema["const"] == "metadata"
    error = call(served, {"target": target, "query": {"text": "retry"}})["error"]
    assert error["code"] == INVALID_PARAMS
    assert error["data"]["reason"] == "invalid_choice"
    assert "result" in call(served, {"target": "metadata", "query": {"text": "retry"}})
    search.assert_called_once()
