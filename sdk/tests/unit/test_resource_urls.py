"""Presentation links survive shared clients without changing verified identity."""

from dataclasses import replace
from unittest.mock import Mock

import pytest
from helpers import RPC_STORE, RPC_URI, BackendStub, RpcResolution, RpcRetrieval
from jsonschema import Draft202012Validator

from csp_sdk.backend import BackendOperations, UriPrefixAddressing
from csp_sdk.backend.contracts import validate_browser_url
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.client.stdio import RpcResolution as RemoteResolution
from csp_sdk.client.stdio import RpcRetrieval as RemoteRetrieval
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc.dispatch import Dispatcher
from csp_sdk.rpc.wire import decode_fetch_content, decode_fetch_source, decode_resolve, project_fetch

LINK = "https://viewer.example/crafts/example?revision=selected#content"


def test_client_and_rpc_preserve_links_outside_integrity_data() -> None:
    """Full and projected retrieval share one link without changing content or metadata."""
    original = RpcRetrieval().fetch(RPC_URI)
    resolved = RpcResolution().resolve(RPC_STORE)
    fetched = replace(original, browser_url=LINK)
    operations = BackendOperations(fetch=lambda _: fetched, resolve=lambda _: replace(resolved, browser_url=LINK))
    backend = BackendStub(operations=operations, addressing=UriPrefixAddressing("csp+demo://"))
    client = Client(backend, MemoryIndexState())
    assert client.fetch(RPC_URI).browser_url == LINK
    assert client.fetch_content(RPC_URI).browser_url == LINK
    assert client.store_resolver.resolve(RPC_STORE).browser_url == LINK
    projected = project_fetch(fetched)
    assert projected["craft"].pop("browser_url") == LINK
    assert projected == project_fetch(original)
    dispatcher = Dispatcher(backend)
    session = Mock(registration=Mock(addressing=backend.addressing), request=Mock(side_effect=dispatcher.call))
    assert RemoteRetrieval(session).fetch_content(RPC_URI).browser_url == LINK
    assert RemoteResolution(session).resolve(RPC_STORE).browser_url == LINK
    for method, params in (
        ("crafts/fetch", {"craft_uri": str(RPC_URI)}),
        ("stores/resolve", {"store_uri": str(RPC_STORE)}),
    ):
        result = dispatcher.call(method, params)
        discovery = dispatcher.discover()
        schema = next(item for item in discovery["methods"] if item["name"] == method)["result"]["schema"]
        validator = Draft202012Validator({"components": discovery["components"], **schema})
        validator.validate(result)
        if method == "crafts/fetch":
            assert result["craft"]["browser_url"] == LINK
            old_result = {key: value for key, value in result.items() if key != "browser_url"} | {"view_url": LINK}
            assert not validator.is_valid(old_result)
            assert decode_fetch_content(result, RPC_URI).browser_url == LINK
            with pytest.raises(InvalidDataError):
                decode_fetch_content(old_result, RPC_URI)
            source = decode_fetch_source(result, RPC_URI)
            assert source.browser_url == LINK
        else:
            store = result["store"]
            assert store["browser_url"] == LINK
            old_store = {key: value for key, value in store.items() if key != "browser_url"} | {"view_url": LINK}
            old_result = {"store": old_store}
            assert not validator.is_valid(old_result)
            assert decode_resolve(result) == resolved.store_metadata
            with pytest.raises(InvalidDataError):
                decode_resolve(old_result)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "javascript:alert(1)",
        "http://viewer.example/craft",
        "https://a:b@viewer.example/",
        "https://viewer.example:0/",
        "https://viewer.example:65536/",
        "https://viewer.example/%GG",
        "https://viewer.example/\n",
        "https://viewer.example/\\file",
        "file:///etc/passwd",
        "file://localhost/etc/passwd",
    ],
)
def test_invalid_wire_links_fail_before_content_reads(value: object) -> None:
    """Explicit null and unsafe destinations cannot reach the download boundary."""
    projected = {**project_fetch(RpcRetrieval().fetch(RPC_URI)), "browser_url": value}
    read = Mock()
    with pytest.raises(InvalidDataError):
        decode_fetch_source(projected, RPC_URI)
    read.assert_not_called()
    store_result = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    ).call("stores/resolve", {"store_uri": str(RPC_STORE)})
    with pytest.raises(InvalidDataError):
        decode_resolve({"store": {**store_result["store"], "browser_url": value}})


@pytest.mark.parametrize("suffix", ["../other", "%2E%2E/other", "folder%2Ffile", "%00", "file?x=1", "file#part"])
def test_local_links_cannot_escape_the_store(suffix: str) -> None:
    """Local presentation uses the same canonical path boundary for every backend client."""
    with pytest.raises(InvalidDataError):
        validate_browser_url("file:///srv/store/" + suffix, StoreUri("csp+file:///srv/store"))


def test_absent_links_and_canonical_local_links() -> None:
    """Backends without a browser representation retain the existing response shape."""
    result = RpcRetrieval().fetch(RPC_URI)
    assert "browser_url" not in project_fetch(result)
    assert decode_fetch_content(project_fetch(result), RPC_URI).browser_url is None
    local = "file:///srv/Team%20crafts/.csp_store/csp_store.json"
    assert validate_browser_url(local, StoreUri("csp+file:///srv/Team%20crafts")) == local
