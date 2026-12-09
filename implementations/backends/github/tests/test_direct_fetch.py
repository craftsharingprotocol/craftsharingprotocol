"""Known Git paths return exact control bytes with current repository access."""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from csp_sdk.client import Client, MemoryIndexState, StdioBackend, StdioRegistration
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File
from csp_sdk.rpc.dispatch import Dispatcher
from helpers import URI, make_backend, revision_files

from csp_backend_github.addressing import GitHubAddressing
from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository
from csp_backend_github.testing.fake_github import FakeGitHub

COLD_CALLS = 2
STORE = StoreUri("csp+https://github.com/alice/store")
PATH = ".csp_store/file.txt"


def repository(
    content: bytes = b"plain\r\ntext", change: Callable[[dict], None] | None = None
) -> tuple[FakeGitHub, Repository]:
    """Inject host response faults independently of the file decoder."""

    class Api(FakeGitHub):
        def _graphql(self, body: dict) -> dict:
            result = super()._graphql(body)
            if change is not None:
                change(result)
            return result

    api = Api()
    api.seed("alice/store", {PATH: content})
    return api, Repository(api, GitHubAddressing("github.com"))


@pytest.mark.parametrize("content", [b"plain\r\ntext", b"\x89PNG\x00\xff\xfe"])
def test_exact_text_and_binary_fallback(content: bytes) -> None:
    """Text preserves original UTF-8 bytes and binary representations use REST."""
    api, reader = repository(content)
    result = reader.files(STORE, {PATH: 100})
    assert result is not None
    assert result.files[PATH].content == content
    assert len(api.calls) == 1 + (content.startswith(b"\x89"))


@pytest.mark.parametrize(("field", "value"), [("isTruncated", True), ("isBinary", None)])
def test_unavailable_text_uses_exact_rest_blob(field: str, value: object) -> None:
    """Truncated or unavailable text cannot supply cached control bytes."""

    def change(result: dict) -> None:
        result["data"]["repository"]["defaultBranchRef"]["target"]["f0"]["object"][field] = value

    api, reader = repository(change=change)
    assert reader.files(STORE, {PATH: 100}).files[PATH].content == b"plain\r\ntext"
    assert len(api.calls) == COLD_CALLS


@pytest.mark.parametrize("fault", ["bytes", "size", "oid", "mode", "path", "missing-alias", "denied", "repository"])
def test_invalid_file_state_fails_closed(fault: str) -> None:
    """Malformed provenance, file modes and access state fail before retry."""

    def change(result: dict) -> None:
        info = result["data"]["repository"]
        target = info["defaultBranchRef"]["target"]
        file = target["f0"]
        if fault == "bytes":
            file["object"]["text"] = "wrong"
        elif fault == "size":
            file["size"] = True
        elif fault == "oid":
            file["object"]["oid"] = "0" * 40
        elif fault == "mode":
            file["mode"] = 0o120000
        elif fault == "path":
            file["path"] = "other"
        elif fault == "missing-alias":
            target.pop("f0")
        elif fault == "denied":
            result["errors"] = [{"type": "FORBIDDEN"}]
        else:
            info["nameWithOwner"] = "alice/other"

    api, reader = repository(change=change)
    with pytest.raises((InvalidDataError, OperationError)):
        reader.files(STORE, {PATH: 100})
    assert len(api.calls) == 1


@pytest.mark.parametrize("fault", ["commit", "tree", "actor", "visibility"])
def test_second_query_stays_on_authorized_commit(fault: str) -> None:
    """Content reads preserve the selected commit and authenticated caller."""

    def change(result: dict) -> None:
        info = result["data"]["repository"]
        if "object" not in info:
            return
        if fault == "commit":
            info["object"]["oid"] = "0" * 40
        elif fault == "tree":
            info["object"]["tree"]["oid"] = "0" * 40
        elif fault == "actor":
            result["data"]["viewer"]["login"] = "mallory"
        else:
            info["visibility"] = "PUBLIC"

    _, reader = repository(change=change)
    first = reader.files(STORE, {PATH: 100})
    assert first is not None
    with pytest.raises(OperationError) as error:
        reader.files(STORE, {"other": 100}, snapshot=first)
    assert (
        error.value.code
        == {
            "actor": "Unauthenticated",
            "visibility": "PermissionDenied",
            "commit": "InvalidStoredData",
            "tree": "InvalidStoredData",
        }[fault]
    )
    if fault == "actor":
        assert error.value.reason == "authentication_changed"


def test_cold_warm_and_restarted_fetches_only_read_control_files(tmp_path: Path) -> None:
    """Caches retain immutable control files while each fetch checks current access."""
    api, backend = make_backend(tmp_path)
    files = revision_files(extra=File("assets/large.bin", b"\x00" * 100_000))
    backend.operations.publish(URI, files)
    api.calls.clear()
    first = backend.operations.fetch(URI)
    assert {file.path for file in first.files.files} == {"craft_manifest.json", "CRAFT.md"}
    assert len(api.calls) == COLD_CALLS
    assert all(target == "graphql" for target, _, _ in api.calls)
    assert all(
        not value.endswith("large.bin")
        for _, _, body in api.calls
        for key, value in body["variables"].items()
        if key.startswith("p")
    )
    api.calls.clear()
    assert backend.operations.fetch(URI) == first
    assert len(api.calls) == 1
    restarted = BackendFactory().github(apis={"github.com": api}, cache_dir=tmp_path)
    api.calls.clear()
    assert restarted.operations.fetch(URI) == first
    assert len(api.calls) == 1
    api.repos["alice/store"]["read"] = False
    with pytest.raises(OperationError):
        restarted.operations.fetch(URI)


def test_graphql_unavailable_fails_without_rest_requests() -> None:
    """A failed entrypoint query cannot switch to a recursive REST fetch."""
    api, backend = make_backend()
    backend.operations.publish(URI, revision_files())
    api.graphql_supported = False
    api.calls.clear()
    with pytest.raises(OperationError) as error:
        backend.operations.fetch(URI)
    assert error.value.code == "NotFound"
    assert [path for path, _, _ in api.calls] == ["graphql"]


def test_sdk_content_resolves_once_then_reads_only_the_entrypoint_and_inventory(tmp_path: Path) -> None:
    """The SDK verifies store identity once before fetching content in a session."""
    api, backend = make_backend(tmp_path)
    files = revision_files(extra=File("assets/large.bin", b"\x00" * 100_000))
    backend.operations.publish(URI, files)
    session = Mock(
        spec=StdioSession,
        registration=StdioRegistration(addressing=GitHubAddressing(), command=("test-backend",)),
    )
    session.request.side_effect = Dispatcher(backend).call
    api.calls.clear()

    client = Client(StdioBackend(session, set()), MemoryIndexState())
    fetched = client.fetch_content(URI).for_use()

    assert fetched.files.files == ()
    assert set(fetched.manifest.files) == {"CRAFT.md", "assets/large.bin"}
    assert fetched.text
    assert [call.args[0] for call in session.request.call_args_list] == ["stores/resolve", "crafts/fetch"]
    assert len(api.calls) == COLD_CALLS + 2
    assert all(endpoint == "graphql" for endpoint, _, _ in api.calls)

    api.calls.clear()
    session.reset_mock()
    assert client.fetch_content(URI).for_use().text == fetched.text
    assert [call.args[0] for call in session.request.call_args_list] == ["crafts/fetch"]
    assert len(api.calls) == 1
