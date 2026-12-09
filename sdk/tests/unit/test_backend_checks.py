"""Contract checks reject broken implementations and accept the read-only fixture."""

import json
from dataclasses import dataclass, replace
from unittest.mock import Mock, call

import pytest
from fixtures.read_only_backend import FixtureResolution, FixtureRetrieval, make_fixture
from helpers import OTHER_ID, BackendStub, build_revision

from csp_sdk.backend import Backend, BackendOperations, FileLink, FileLinkPolicy, UriPrefixAddressing
from csp_sdk.errors import PermissionDeniedError
from csp_sdk.model import CraftUri, encode_index, parse_index
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.revision import File
from csp_sdk.testing import check_reads, check_rpc_reads, rpc


@dataclass
class ReadFixture:
    """Mutable fixture controls and explicitly composed public operations."""

    retrieval: FixtureRetrieval
    resolution: FixtureResolution
    addressing = UriPrefixAddressing("csp+demo://")

    @property
    def operations(self) -> BackendOperations:
        """Bind the current fixture dependencies for a contract check."""
        return BackendOperations(
            fetch=self.retrieval.fetch,
            resolve=self.resolution.resolve,
            list_crafts=self.retrieval.list_crafts,
            search=self.retrieval.search,
            content_search=False,
        )


def fixture_backend() -> tuple[ReadFixture, CraftUri, CraftUri]:
    """Build isolated fixture controls and their published and missing addresses."""
    retrieval, resolution = make_fixture()
    fixture = ReadFixture(retrieval, resolution)
    uri = retrieval.revision.uri
    return fixture, uri, CraftUri(uri.store, OTHER_ID)


def test_fixture_read_contract() -> None:
    """The read-only fixture passes direct and stream-binding contracts."""
    backend, uri, missing = fixture_backend()
    assert check_reads(backend, uri, missing).metadata.id == uri.id
    check_rpc_reads(backend, uri, missing)


@pytest.mark.parametrize("field", ["create_store", "update_store"])
def test_read_contract_with_store_administration(field: str) -> None:
    """Read parity accounts for optional store methods without invoking mutations."""
    roles, uri, missing = fixture_backend()
    mutation = Mock()
    check_rpc_reads(BackendStub(replace(roles.operations, **{field: mutation}), roles.addressing), uri, missing)
    mutation.assert_not_called()


@pytest.mark.parametrize("failure", ["metadata", "identity", "audience"])
def test_full_resolution_rejects_invalid_state(failure: str) -> None:
    """Resolve preserves canonical identity and valid audience scope."""
    backend, uri, missing = fixture_backend()
    resolved = backend.resolution.result
    metadata = load(resolved.store_metadata, "store metadata")
    changed = {
        "metadata": {"store_metadata": b"{}"},
        "identity": {"store_metadata": dump({**metadata, "uri": "csp+demo://example/other"})},
        "audience": {"store_audience": "invalid"},
    }
    conditional = replace(resolved, **changed[failure])
    resolution = Mock(spec=FixtureResolution)
    resolution.resolve.return_value = conditional
    with pytest.raises(InvalidDataError):
        check_reads(
            replace(backend, resolution=resolution),
            uri,
            missing,
        )


@pytest.mark.parametrize("failure", ["metadata", "changed-metadata", "audience"])
def test_rpc_full_resolution_rejects_invalid_state(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A full RPC reply is validated before it can pass the parity check."""
    backend, uri, missing = fixture_backend()
    request = rpc._request  # noqa: SLF001

    def broken(backend: Backend, method: str, params: dict) -> dict:
        response = request(backend, method, params)
        if method == "stores/resolve":
            result = request(backend, method, {"store_uri": params["store_uri"]})["result"]
            if failure == "metadata":
                result["store"]["metadata"] = {}
            elif failure == "changed-metadata":
                result["store"]["metadata"]["description"] = "Other metadata"
            elif failure == "audience":
                result["store"]["audience"] = {"scope": "invalid"}
            response["result"] = result
        return response

    monkeypatch.setattr(rpc, "_request", broken)
    with pytest.raises(InvalidDataError):
        check_rpc_reads(backend, uri, missing)


def test_index_encoding_is_not_a_contract_requirement() -> None:
    """Fetch and RPC may serialize an equivalent index differently."""
    backend, uri, missing = fixture_backend()
    original = backend.retrieval.revision
    index = parse_index(json.dumps(original.index.document(), indent=2).encode(), uri.store, uri.id)
    backend.retrieval.revision = replace(original, index=index)
    check_rpc_reads(backend, uri, missing)


def test_rpc_reads_accept_large_revision() -> None:
    """Valid revision responses may exceed the ordinary document parser's limit."""
    backend, uri, missing = fixture_backend()
    files, digest = build_revision(extra=(File("references/large.md", b"x" * 800_000),))
    original = backend.retrieval.revision
    data = original.index.document()
    record = data["revisions"][data["default_revision_digest"]]
    data.update({"default_revision_digest": digest, "revisions": {digest: record}})
    index = encode_index(data, uri.store)
    backend.retrieval.revision = replace(original, files=files, index=index)
    check_rpc_reads(backend, uri, missing)


@pytest.mark.parametrize("outcome", ["valid", "inline", "wrong-size", "wrong-content", "wrong-type", "denied"])
def test_rpc_reads_check_downloaded_file_links(outcome: str) -> None:
    """URL delivery preserves read parity through an application-controlled fixture downloader."""
    roles, uri, missing = fixture_backend()
    payload = File("references/payload.bin", b"\xff" * (1024 * 1024))
    files, selected = build_revision(extra=(payload,))
    original = roles.retrieval.revision
    data = original.index.document()
    record = data["revisions"][data["default_revision_digest"]]
    data.update({"default_revision_digest": selected, "revisions": {selected: record}})
    roles.retrieval.revision = replace(original, files=files, index=encode_index(data, uri.store))
    provider = Mock(
        side_effect=lambda address, file: FileLink(
            file.path, "https://storage.example/file", address, len(file.content)
        )
    )
    backend = BackendStub(replace(roles.operations, file_link=FileLinkPolicy().wrap(provider)), roles.addressing)
    content = {
        "valid": payload.content,
        "wrong-size": b"",
        "wrong-content": b"\x00" * len(payload.content),
        "wrong-type": None,
    }.get(outcome)
    download = Mock(return_value=content)
    if outcome == "denied":
        download.side_effect = PermissionError("untrusted origin")
    if outcome == "inline":
        check_rpc_reads(backend, uri, missing)
        provider.assert_not_called()
    elif outcome == "valid":
        check_rpc_reads(backend, uri, missing, download=download)
        link = FileLink(
            payload.path, "https://storage.example/file", CraftUri(uri.store, uri.id, selected), len(payload.content)
        )
        assert download.call_args_list == [call(link)]
    else:
        error = PermissionError if outcome == "denied" else InvalidDataError
        with pytest.raises(error):
            check_rpc_reads(backend, uri, missing, download=download)


@pytest.mark.parametrize("failure", ["missing-success", "wrong-error", "identity"])
def test_read_contract_rejects_broken_backend(failure: str) -> None:
    """Each fixture violates a different externally observable backend promise."""
    backend, uri, missing = fixture_backend()
    retrieval = Mock(spec=FixtureRetrieval, wraps=backend.retrieval)
    if failure in {"missing-success", "wrong-error"}:

        def fetch(address: CraftUri) -> object:
            if address == missing:
                if failure == "wrong-error":
                    raise PermissionDeniedError("not a missing-resource error")
                return backend.retrieval.fetch(uri)
            return backend.retrieval.fetch(address)

        retrieval.fetch.side_effect = fetch
    else:
        retrieval.fetch.return_value = replace(backend.retrieval.fetch(uri), uri=missing)
    with pytest.raises(InvalidDataError):
        check_reads(
            replace(backend, retrieval=retrieval),
            uri,
            missing,
        )


@pytest.mark.parametrize("failure", ["discovery", "error", "extra-catalog", "resolve-envelope", "fetch-count"])
def test_rpc_contract_rejects_broken_binding(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutate actual RPC replies to prove parity checks catch binding regressions."""
    backend, uri, missing = fixture_backend()
    request = rpc._request  # noqa: SLF001

    def broken(backend: Backend, method: str, params: dict) -> dict:
        response = request(backend, method, params)
        if failure == "discovery" and method == "rpc.discover":
            response["result"]["methods"].pop()
        elif failure == "error" and params.get("craft_uri") == str(missing):
            response["error"]["code"] = 1003
        elif failure == "extra-catalog" and method == "stores/resolve":
            response["result"]["catalog"] = {}
        elif failure == "resolve-envelope" and method == "stores/resolve":
            response["result"] = {"stores": [response["result"]]}
        elif failure == "fetch-count" and method == "crafts/fetch" and "result" in response:
            response["result"]["craft"].pop("index")
        return response

    monkeypatch.setattr(rpc, "_request", broken)
    with pytest.raises(InvalidDataError):
        check_rpc_reads(backend, uri, missing)
