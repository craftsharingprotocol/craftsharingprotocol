"""GitHub browser pages identify the exact repository snapshot and selected revision."""

from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.client.stdio import RpcPublisher, RpcUpdater
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.rpc.dispatch import Dispatcher
from helpers import ID, STORE, URI, make_backend, revision_files

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.store_reader import StoreReader


@pytest.mark.parametrize("direct", [True, False])
def test_selected_revision_has_commit_pinned_browser_page(*, direct: bool) -> None:
    """Direct and tree reads agree after the default revision and name change."""
    api, backend = make_backend()
    first = revision_files()
    dispatcher = Dispatcher(backend)
    session = Mock(registration=Mock(addressing=backend.addressing), request=Mock(side_effect=dispatcher.call))
    publisher = RpcPublisher(session)
    published = publisher.publish(URI, first)
    assert f"/blob/{api.repos['alice/store']['head']}/" in published.browser_url
    assert publisher.publish(URI, first).browser_url == published.browser_url
    updater = RpcUpdater(session)
    second = revision_files(name="renamed", prior=first)
    updated = updater.update(URI, second, published.index.digest)
    assert updater.update(URI, second, published.index.digest).browser_url == updated.browser_url
    head = api.repos["alice/store"]["head"]
    hits = dispatcher.call("crafts/search", {"store_uris": [str(STORE)]})["hits"]
    rows = dispatcher.call("crafts/list", {"store_uri": str(STORE)})["crafts"]
    assert hits[0]["craft"]["browser_url"] == rows[0]["browser_url"] == updated.browser_url
    client = Client(backend, MemoryIndexState())
    with nullcontext() if direct else patch.object(StoreReader, "fetch", return_value=None):
        for pin in (None, published.revision):
            uri = CraftUri(STORE, ID, pin)
            result = client.fetch_content(uri)
            expected = (
                f"https://github.com/alice/store/blob/{head}/.csp_store/crafts/{ID}"
                f"/revisions/{result.revision.digest.removeprefix('sha256:')}/CRAFT.md"
            )
            assert result.browser_url == expected
            if pin is None:
                assert updated.browser_url == expected
            assert client.fetch(uri).browser_url == expected
            assert Dispatcher(backend).call("crafts/fetch", {"craft_uri": str(uri)})["craft"]["browser_url"] == expected
    assert client.store_resolver.resolve(STORE).browser_url == "https://github.com/alice/store"
    resolved = Dispatcher(backend).call("stores/resolve", {"store_uri": str(STORE)})
    assert resolved["store"]["browser_url"] == "https://github.com/alice/store"


def test_enterprise_browser_links_use_configured_host() -> None:
    """Browser navigation does not hardcode the GitHub deployment."""
    location = GitHubAddressing("ghe.example.com").parse(StoreUri("csp+https://ghe.example.com/dev/crafts"))
    assert location.url() == "https://ghe.example.com/dev/crafts"
    assert location.url("blob/commit/path with spaces/CRAFT.md") == (
        "https://ghe.example.com/dev/crafts/blob/commit/path%20with%20spaces/CRAFT.md"
    )
