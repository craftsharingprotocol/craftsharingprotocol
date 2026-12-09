"""File presentation links name existing verified documents on the backend filesystem."""

from pathlib import Path
from urllib.parse import unquote, urlsplit

from csp_sdk.backend import CraftListRequest, SearchRequest
from csp_sdk.client import Client, MemoryIndexState
from csp_sdk.model.identity import CraftUri
from csp_sdk.rpc.dispatch import Dispatcher
from helpers import ID, USER_URI, bundle, seed, selected

from csp_backend_file.factory import BackendFactory


def test_file_links_preserve_selected_revision_and_encoded_store_path(tmp_path: Path) -> None:
    """The shared client and RPC return usable local paths after a revision update."""
    root = tmp_path / "Team crafts é%2F"
    first = bundle()
    store = seed(root, first)
    backend = BackendFactory().file(roots=(root,), user_uri=USER_URI)
    original = backend.operations.fetch(CraftUri(store, ID))
    client = Client(backend, MemoryIndexState())
    updated = client.updater.update(CraftUri(store, ID), bundle(prior=first, body="Revised."), original.index.digest)
    search = client.search.search(SearchRequest(stores=(store,)))
    page = client.lister.list(CraftListRequest(store))
    assert search.hits[0].browser_url == page.crafts[0].browser_url == updated.browser_url
    for pin in (None, selected(first)):
        uri = CraftUri(store, ID, pin)
        result = client.fetch_content(uri)
        expected = (
            root / ".csp_store/crafts" / ID / "revisions" / result.revision.digest.removeprefix("sha256:") / "CRAFT.md"
        )
        assert result.browser_url == expected.as_uri()
        assert client.fetch(uri).browser_url == result.browser_url
        assert Path(unquote(urlsplit(result.browser_url).path)).read_bytes() == expected.read_bytes()
        wire = Dispatcher(backend).call("crafts/fetch", {"craft_uri": str(uri)})
        assert wire["craft"]["browser_url"] == result.browser_url
    expected_store = (root / ".csp_store/csp_store.json").as_uri()
    assert client.store_resolver.resolve(store).browser_url == expected_store
    resolved = Dispatcher(backend).call("stores/resolve", {"store_uri": str(store)})
    assert resolved["store"]["browser_url"] == expected_store
