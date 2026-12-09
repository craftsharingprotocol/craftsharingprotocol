"""Pinned file retrieval rejects invalid addresses and preserves exact bytes."""

from dataclasses import replace
from unittest.mock import Mock, call

import pytest
from helpers import RPC_URI, BackendStub, RpcResolution, RpcRetrieval, build_revision, fetch_projection

from csp_sdk.backend import BackendOperations, FileLink, FileLinkPolicy, UriPrefixAddressing
from csp_sdk.client.stdio import RpcAssetRetrieval
from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model import encode_index
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.revision import File, RevisionFiles
from csp_sdk.rpc.dispatch import Dispatcher, RpcError
from csp_sdk.rpc.methods import Method
from csp_sdk.rpc.wire import decode_asset, decode_asset_or_link

INVALID_PARAMS = -32602
METHOD_NOT_FOUND = -32601
NOT_FOUND = 1001
INVALID_STORED_DATA = 1008
PINNED_URI = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)


def dispatcher(file: File) -> tuple[Dispatcher, Mock]:
    """Compose a read-only server with an independently controlled file operation."""
    fetch_file = Mock(return_value=file)
    return Dispatcher(
        BackendStub(
            operations=BackendOperations(
                fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve, fetch_file=fetch_file
            ),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    ), fetch_file


@pytest.mark.parametrize(
    "file",
    [
        File("references/unicode.md", b"name: caf\xc3\xa9\r\n"),
        File("references/empty.txt", b""),
        File("references/scripts/run.sh", b"#!/bin/sh\n", executable=True),
        File("references/assets/image.png", b"\x89PNG\r\n\x1a\n\xff"),
    ],
)
def test_file_rpc_preserves_exact_bytes_without_mode(file: File) -> None:
    """Text, binary, empty files and scripts survive the RPC boundary."""
    server, fetch_file = dispatcher(file)
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    result = server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": file.path})
    assert set(result) == {"asset"}
    assert result["asset"]["size"] == len(file.content)
    assert "executable" not in result["asset"]
    assert decode_asset(result, file.path) == replace(file, executable=False)
    fetch_file.assert_called_once_with(uri, file.path)


@pytest.mark.parametrize("path", ["../CRAFT.md", "/CRAFT.md", "references//x", "references/./x", "content\\x", ""])
def test_invalid_paths_never_reach_backend(path: str) -> None:
    """Reject unsafe paths before invoking a backend."""
    server, fetch_file = dispatcher(File("CRAFT.md", b""))
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": path})
    assert error.value.code == INVALID_PARAMS
    fetch_file.assert_not_called()


def test_unpinned_request_never_reaches_backend() -> None:
    """A file read must address one immutable revision."""
    server, fetch_file = dispatcher(File("CRAFT.md", b""))
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(RPC_URI), "path": "CRAFT.md"})
    assert error.value.code == INVALID_PARAMS
    fetch_file.assert_not_called()


def test_file_retrieval_can_use_complete_backend_fetch() -> None:
    """A complete in-process fetch supplies assets when no optimized operation is available."""
    asset = File("references/example.md", b"Example")
    original = RpcRetrieval().fetch(RPC_URI)
    files, selected = build_revision(extra=(asset,))
    index = original.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    uri = replace(RPC_URI, digest=selected)
    fetched = replace(original, uri=uri, index=encode_index(index, uri.store), files=files)
    server = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=Mock(return_value=fetched), resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    assert Method.CRAFT_ASSET_FETCH in {method["name"] for method in server.discover()["methods"]}
    result = server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": asset.path})
    assert decode_asset(result, asset.path) == asset


@pytest.mark.parametrize("path", ["CRAFT.md", "craft_manifest.json"])
def test_control_files_are_rejected_before_asset_retrieval(path: str) -> None:
    """Control documents cannot be fetched as bytes or through a storage link."""
    server, fetch = dispatcher(File(path, b"control"))
    link = Mock()
    server.operations = replace(server.operations, fetch_file_link=link)
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(PINNED_URI), "path": path, "accept": ["url"]})
    assert error.value.code == INVALID_PARAMS
    assert error.value.data == {"reason": "invalid_value", "parameter": "/path"}
    fetch.assert_not_called()
    link.assert_not_called()


@pytest.mark.parametrize(
    ("path", "code", "data"),
    [
        ("references/private-request-path.md", NOT_FOUND, {"resource": {"kind": "file"}}),
        ("craft_index.json", INVALID_PARAMS, {"reason": "not_in_revision", "resource": {"kind": "craft_index"}}),
    ],
)
def test_fallback_file_absence_has_public_context(path: str, code: int, data: dict) -> None:
    """File requests distinguish absent content from publication state outside a revision."""
    fetched = RpcRetrieval().fetch(RPC_URI)
    uri = replace(RPC_URI, digest=fetched.index.default_revision_digest)
    server = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=RpcRetrieval().fetch, resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": path})
    assert error.value.code == code
    assert error.value.data == data
    assert path not in str(error.value.data)


@pytest.mark.parametrize("path", ["references/private-request-path.md", "craft_index.json"])
def test_fallback_missing_published_bytes_remain_invalid_stored_data(path: str) -> None:
    """Corruption takes precedence over requested path absence."""
    fetched = RpcRetrieval().fetch(RPC_URI)
    uri = replace(RPC_URI, digest=fetched.index.default_revision_digest)
    incomplete = RevisionFiles(tuple(file for file in fetched.files.files if file.path != "CRAFT.md"))
    fetch = Mock(return_value=replace(fetched, uri=uri, files=incomplete))
    server = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=fetch, resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": path})
    assert error.value.code == INVALID_STORED_DATA
    assert error.value.data == {"reason": "membership_mismatch", "resource": {"kind": "revision"}}


@pytest.mark.parametrize("method", [Method.CRAFT_FETCH, Method.CRAFT_ASSET_FETCH])
@pytest.mark.parametrize(
    ("path", "kind"),
    [("craft_manifest.json", "craft_manifest"), ("CRAFT.md", "craft_metadata"), ("references/support.md", "file")],
)
def test_damaged_artifact_identifies_failure_not_requested_path(method: str, path: str, kind: str) -> None:
    """A corrupt listed file is named by kind and path; the requested path is never echoed."""
    fetched = RpcRetrieval().fetch(RPC_URI)
    files, selected = build_revision(extra=(File("references/support.md", b"Support"),))
    index = fetched.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    fetched = replace(fetched, files=files, index=encode_index(index, fetched.uri.store))
    uri = replace(fetched.uri, digest=selected)
    damaged = RevisionFiles(
        tuple(replace(file, content=b"invalid") if file.path == path else file for file in fetched.files.files)
    )
    fetch = Mock(return_value=replace(fetched, uri=uri, files=damaged))
    server = Dispatcher(
        BackendStub(
            operations=BackendOperations(fetch=fetch, resolve=RpcResolution().resolve),
            addressing=UriPrefixAddressing("csp+demo://"),
        )
    )
    params = {"craft_uri": str(uri)}
    if method == Method.CRAFT_ASSET_FETCH:
        params["path"] = "references/private-request-path.md"
    with pytest.raises(RpcError) as error:
        server.call(method, params)
    assert error.value.code == INVALID_STORED_DATA
    assert error.value.data["resource"] == {"kind": kind, "path": path}
    assert "private-request-path" not in str(error.value.data)


@pytest.mark.parametrize(
    "record",
    [
        {"path": "references/example.md", "text": ""},
        {"craft_uri": str(PINNED_URI), "text": ""},
        {"text": "", "executable": False},
        {"text": "", "base64": ""},
        {},
        {"text": None},
    ],
)
def test_invalid_file_response_is_rejected(record: dict) -> None:
    """Reject missing, ambiguous, or extra asset fields."""
    with pytest.raises(InvalidDataError):
        decode_asset({"asset": {"size": 0, **record}}, "references/example.md")


def test_rpc_file_client_preserves_pinned_request() -> None:
    """The transport sends the selected revision and decodes exact UTF-8 bytes."""
    session = Mock()
    session.registration.addressing = UriPrefixAddressing("csp+demo://")
    session.request.return_value = {"asset": {"size": 13, "text": "name: retry\r\n"}}
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    path = "references/example.md"
    assert RpcAssetRetrieval(session).fetch_asset(uri, path) == File(path, b"name: retry\r\n")
    session.request.assert_called_once_with(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": path})


@pytest.mark.parametrize(
    ("file", "accept", "linked"),
    [
        (File("references/payload.bin", b"\xff" * 4), ["text", "base64", "url"], False),
        (File("references/signals.csv", b"signal,next\n"), ["text", "base64", "url"], False),
        (File("references/signals.csv", b"signal,next\n"), ["url"], True),
        (File("references/signals.csv", b"signal,next\n" * 100_000), ["text", "base64", "url"], True),
        (File("references/data", b"\xff"), ["text", "url"], True),
    ],
)
def test_file_links_prefer_size_but_allow_small_without_usable_inline(
    file: File, accept: list[str], *, linked: bool
) -> None:
    """Choose by size and fall back to links when inline delivery is unusable."""
    server, _ = dispatcher(file)
    provider = Mock(return_value=FileLink(file.path, "https://storage.example/file", PINNED_URI, len(file.content)))
    server.operations = replace(server.operations, file_link=FileLinkPolicy().wrap(provider))
    uri = PINNED_URI
    params = {"craft_uri": str(uri), "path": file.path, "accept": accept}
    result = server.call(Method.CRAFT_ASSET_FETCH, params)
    if linked:
        assert result == {"asset": {"size": len(file.content), "url": "https://storage.example/file"}}
        provider.assert_called_once_with(uri, file)
    else:
        assert decode_asset(result, file.path) == file
        provider.assert_not_called()


@pytest.mark.parametrize("options", [{}, {"accept": ["text", "base64"]}])
def test_binary_defaults_to_inline_without_requesting_a_link(options: dict[str, list[str]]) -> None:
    """A default or explicit inline request avoids an extra storage lookup."""
    file = File("references/payload.bin", b"\xff")
    server, _ = dispatcher(file)
    provider = Mock()
    server.operations = replace(server.operations, file_link=provider)

    result = server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(PINNED_URI), "path": file.path, **options})

    assert decode_asset(result, file.path) == file
    provider.assert_not_called()


@pytest.mark.parametrize(("accept", "allow_small"), [(["url"], True), (["base64", "url", "text"], False)])
def test_immutable_file_link_precedes_payload_read(accept: list[str], *, allow_small: bool) -> None:
    """An opt-in binary capability bypasses the backend byte retrieval role."""
    file = File("references/payload.bin", b"\xff")
    server, fetch_file = dispatcher(file)
    link = FileLink(file.path, "https://storage.example/file", PINNED_URI, len(file.content))
    provider = Mock(return_value=link)
    server.operations = replace(server.operations, fetch_file_link=provider)

    result = server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(PINNED_URI), "path": file.path, "accept": accept})

    assert decode_asset_or_link(result, file.path, uri=PINNED_URI) == link
    provider.assert_called_once_with(PINNED_URI, file.path, allow_small=allow_small)
    fetch_file.assert_not_called()


@pytest.mark.parametrize("available", [False, True])
def test_unavailable_file_link_falls_back_inline(*, available: bool) -> None:
    """An absent provider or unsupported storage object preserves exact binary bytes."""
    file = File("references/payload.bin", b"\xff")
    server, _ = dispatcher(file)
    server.operations = replace(server.operations, file_link=Mock(return_value=None) if available else None)
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    result = server.call(
        Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": file.path, "accept": ["text", "base64", "url"]}
    )
    assert decode_asset(result, file.path) == file


@pytest.mark.parametrize(
    ("file", "accept", "expected_form"),
    [
        (File("references/unicode.md", b"caf\xc3\xa9\r\n"), ["text"], "text"),
        (File("references/unicode.md", b"caf\xc3\xa9\r\n"), ["base64"], "base64"),
        (File("references/unicode.md", b"caf\xc3\xa9\r\n"), ["base64", "text"], "text"),
        (File("references/payload.bin", b"\xff"), ["base64"], "base64"),
        (File("references/payload.bin", b"\xff"), ["text"], None),
        (File("references/payload.bin", b"\xff"), ["url"], None),
        (File("references/unicode.md", b"caf\xc3\xa9\r\n"), ["url"], None),
    ],
)
def test_file_response_is_one_of_the_accepted_forms(file: File, accept: list[str], expected_form: str | None) -> None:
    """Require a listed representation or an actionable parameter error."""
    server, _ = dispatcher(file)
    params = {"craft_uri": str(PINNED_URI), "path": file.path, "accept": accept}
    if expected_form is None:
        with pytest.raises(RpcError) as error:
            server.call(Method.CRAFT_ASSET_FETCH, params)
        assert error.value.code == INVALID_PARAMS
        assert error.value.data == {"reason": "response_form_unavailable", "parameter": "/accept"}
        return

    result = server.call(Method.CRAFT_ASSET_FETCH, params)
    assert set(result["asset"]) == {"size", expected_form}
    assert decode_asset(result, file.path) == file


@pytest.mark.parametrize(
    ("accept", "parameter"),
    [
        (None, "/accept"),
        (True, "/accept"),
        ("url", "/accept"),
        ([], "/accept"),
        (["url", "url"], "/accept"),
        (["stream"], "/accept/0"),
    ],
)
def test_invalid_file_response_forms_never_reach_backend(accept: object, parameter: str) -> None:
    """Reject malformed response choices before reading the file."""
    file = File("references/example.md", b"")
    server, fetch_file = dispatcher(file)
    with pytest.raises(RpcError) as error:
        server.call(Method.CRAFT_ASSET_FETCH, {"craft_uri": str(PINNED_URI), "path": file.path, "accept": accept})
    assert error.value.code == INVALID_PARAMS
    if accept is None:
        assert error.value.data == {"reason": "null_not_allowed", "parameter": "/accept"}
    assert error.value.data["parameter"] == parameter
    fetch_file.assert_not_called()


def test_shared_file_link_policy_preserves_verified_inline_bytes() -> None:
    """A backend-independent provider failure retains the exact verified RPC file."""
    file = File("references/payload.bin", b"\xff" * (1024 * 1024))
    server, _ = dispatcher(file)
    provider = Mock(side_effect=UnavailableError("location lookup unavailable"))
    server.operations = replace(server.operations, file_link=FileLinkPolicy().wrap(provider))
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)

    result = server.call(
        Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": file.path, "accept": ["text", "base64", "url"]}
    )

    assert decode_asset(result, file.path) == file
    provider.assert_called_once_with(uri, file)


def test_provider_cannot_substitute_another_file_location() -> None:
    """An optional storage provider must preserve the verified requested path."""
    server, _ = dispatcher(File("references/payload.bin", b"\xff"))
    server.operations = replace(
        server.operations,
        file_link=Mock(return_value=FileLink("references/other.bin", "https://storage.example/other", PINNED_URI, 1)),
    )
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    with pytest.raises(RpcError) as error:
        server.call(
            Method.CRAFT_ASSET_FETCH,
            {"craft_uri": str(uri), "path": "references/payload.bin", "accept": ["text", "base64", "url"]},
        )
    assert error.value.code == INVALID_STORED_DATA


@pytest.mark.parametrize("parameter", ["accept_url", "accept-url", "link-threshold-bytes", "file-link-min-size"])
def test_client_cannot_override_backend_link_threshold(parameter: str) -> None:
    """Size policy is absent from the wire request contract."""
    server, role = dispatcher(File("references/payload.bin", b"\xff"))
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    with pytest.raises(RpcError) as error:
        server.call(
            Method.CRAFT_ASSET_FETCH,
            {"craft_uri": str(uri), "path": "references/payload.bin", parameter: 1},
        )
    assert error.value.code == INVALID_PARAMS
    role.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "http://storage.example/file",
        "HTTPS://storage.example/file",
        "file:///secret",
        "https://user:pass@storage.example/file",
        "https://storage.example/file#fragment",
        "https://storage.example/file\n",
        "https://storage.example:bad/file",
        "https://storage.example\\evil/file",
    ],
)
def test_file_links_require_unambiguous_https_capabilities(url: str) -> None:
    """Reject credential-bearing, local, malformed, or ambiguous download addresses."""
    with pytest.raises(InvalidDataError):
        decode_asset_or_link(
            {"asset": {"size": 1, "url": url}},
            "references/payload.bin",
            uri=PINNED_URI,
        )


@pytest.mark.parametrize(
    "url",
    [
        "file://remote/srv/payload.bin",
        "file://localhost/srv/payload.bin",
        "file:/srv/payload.bin",
        "file:///srv/../payload.bin",
        "file:///srv/%2E%2E/payload.bin",
        "file:///srv/a%2Fb.bin",
        "file:///srv/a%00b.bin",
        "file:///srv/payload.bin?query",
        "file:///srv/payload.bin#fragment",
    ],
)
def test_local_file_links_reject_ambiguous_addresses(url: str) -> None:
    """Local transfers accept canonical absolute paths without remote authorities or traversal."""
    uri = replace(PINNED_URI, store=StoreUri("csp+file:///srv"))
    with pytest.raises(InvalidDataError):
        FileLink("references/payload.bin", url, uri, 1)


def test_local_file_links_decode_for_file_stores() -> None:
    """Wire decoding preserves a canonical local URL for application-owned downloading."""
    uri = replace(PINNED_URI, store=StoreUri("csp+file:///srv"))
    result = decode_asset_or_link(
        {"asset": {"size": 1, "url": "file:///srv/team%20space/payload.bin"}},
        "references/payload.bin",
        uri=uri,
    )
    assert result == FileLink("references/payload.bin", "file:///srv/team%20space/payload.bin", uri, 1)


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("references/payload.bin", {"path": "other"}),
        ("references/payload.bin", {"base64": "/w=="}),
        ("references/payload.bin", {"text": "text"}),
        ("CRAFT.md", {}),
    ],
)
def test_file_links_reject_control_paths_or_extra_fields(path: str, extra: dict) -> None:
    """A location cannot supplement inline bytes or replace a control document."""
    with pytest.raises(InvalidDataError):
        decode_asset_or_link(
            {"asset": {"size": 1, "url": "https://storage.example/file", **extra}}, path, uri=PINNED_URI
        )


def test_client_returns_link_without_downloading() -> None:
    """Applications receive an opaque capability and retain their own download policy."""
    session = Mock()
    session.registration.scheme = "demo"
    session.request.return_value = {
        "asset": {"size": 1048576, "url": "https://storage.example/file?capability=example"},
    }
    uri = replace(RPC_URI, digest=RpcRetrieval().fetch(RPC_URI).index.default_revision_digest)
    retrieval = RpcAssetRetrieval(session)
    result = retrieval.fetch_asset_or_link(uri, "references/payload.bin")
    assert result == FileLink(
        "references/payload.bin", "https://storage.example/file?capability=example", PINNED_URI, 1048576
    )
    assert "capability" not in repr(result)
    session.request.assert_called_once_with(
        Method.CRAFT_ASSET_FETCH,
        {"craft_uri": str(uri), "path": "references/payload.bin", "accept": ["text", "base64", "url"]},
    )
    with pytest.raises(OperationError, match="download"):
        retrieval.fetch_asset(uri, "references/payload.bin")


@pytest.mark.parametrize("representation", [{"text": "é"}, {"base64": "w6k="}, {"url": "https://storage.example/file"}])
@pytest.mark.parametrize(
    "metadata",
    [
        {"size": -1},
        {"size": 16777217},
        {"size": True},
        {"size": "2"},
        {"size": 2.0},
        {"size": None},
    ],
)
def test_file_response_metadata_must_match_contract(representation: dict, metadata: dict) -> None:
    """All delivery forms bind a bounded original byte count to the requested revision."""
    record = {"asset": {"size": 2, **representation, **metadata}}
    with pytest.raises(InvalidDataError):
        decode_asset_or_link(record, "references/payload.bin", uri=PINNED_URI)


@pytest.mark.parametrize("representation", [{"text": "é"}, {"base64": "w6k="}, {"url": "https://storage.example/file"}])
def test_file_response_requires_size_and_wrapper(representation: dict) -> None:
    """Every representation requires both the wrapper and the original byte count."""
    for record in ({"asset": representation}, {"size": 2, **representation}):
        with pytest.raises(InvalidDataError):
            decode_asset_or_link(record, "references/payload.bin", uri=PINNED_URI)


@pytest.mark.parametrize("representation", [{"text": "é"}, {"base64": "w6k="}])
@pytest.mark.parametrize("size", [0, 1, 3])
def test_inline_size_matches_original_utf8_bytes(representation: dict, size: int) -> None:
    """Neither character count nor encoded Base64 length substitutes for byte length."""
    record = {"asset": {"size": size, **representation}}
    with pytest.raises(InvalidDataError):
        decode_asset_or_link(record, "references/payload.bin", uri=PINNED_URI)


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"", InvalidDataError),
        (b"bad", InvalidDataError),
        ("not bytes", InvalidDataError),
        (None, InvalidDataError),
        (b"no", IntegrityError),
        (b"ok", None),
    ],
)
def test_standalone_download_uses_the_pinned_manifest(content: object, error: type[Exception] | None) -> None:
    """A standalone byte request verifies the exact size and hash before returning bytes."""
    payload = File("references/payload.bin", b"ok", executable=True)
    files, selected = build_revision(extra=(payload,))
    uri = replace(PINNED_URI, digest=selected)
    fetched = RpcRetrieval().fetch(RPC_URI)
    index = fetched.index.document()
    index["revisions"] = {selected: index["revisions"][index["default_revision_digest"]]}
    index["default_revision_digest"] = selected
    projection = fetch_projection(replace(fetched, uri=uri, index=encode_index(index, uri.store), files=files))
    url = "https://storage.example/file?capability=secret"
    session = Mock()
    session.registration.scheme = "demo"
    session.request.side_effect = [
        {"asset": {"size": 2, "url": url}},
        projection,
    ]
    download = Mock(return_value=content)

    fetch = RpcAssetRetrieval(session, download=download).fetch_asset
    if error is None:
        assert fetch(uri, payload.path) == payload
    else:
        with pytest.raises(error) as caught:
            fetch(uri, payload.path)
        assert "secret" not in str(caught.value)

    assert session.request.call_args_list == [
        call(
            Method.CRAFT_ASSET_FETCH, {"craft_uri": str(uri), "path": payload.path, "accept": ["text", "base64", "url"]}
        ),
        call(Method.CRAFT_FETCH, {"craft_uri": str(uri)}),
    ]
    download.assert_called_once_with(FileLink(payload.path, url, uri, 2))


def test_local_download_paths_are_independent_of_revision_filenames() -> None:
    """Trusted storage locations may contain dot directories without exposing dot attachments."""
    uri = replace(PINNED_URI, store=StoreUri("csp+file:///srv/team"))
    link = FileLink("references/payload.bin", "file:///srv/team/.csp_store/assets/payload.bin", uri, 1)
    assert link.url == "file:///srv/team/.csp_store/assets/payload.bin"
    with pytest.raises(InvalidDataError):
        FileLink(".git/hooks/post-checkout", link.url, uri, 1)
