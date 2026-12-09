"""Read parity through the SDK's JSON-RPC stream binding, without launching a process."""

from collections.abc import Callable, Mapping
from io import BytesIO
from typing import cast

from csp_sdk.backend import Backend, CraftListPage, CraftListRequest, FileLink, ResolveResult, validate_list_page
from csp_sdk.model import CraftUri
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.publication import first_publication_holds, prepare_revision
from csp_sdk.model.revision import CRAFT_MANIFEST_FILENAME, File, RevisionFiles
from csp_sdk.rpc.discovery import LOCAL_LIMITS, decode_discovery
from csp_sdk.rpc.dispatch import INVALID_PARAMS, METHOD_NOT_FOUND
from csp_sdk.rpc.wire import (
    ASSET_RESPONSES,
    ERROR_NAMES,
    MAX_MESSAGE_BYTES,
    decode_asset_or_link,
    decode_craft_list,
    decode_fetch_content,
    decode_resolve,
    decode_search,
    encode_content,
    encode_publication,
)
from csp_sdk.server import serve_streams
from csp_sdk.testing.reads import check_reads, require

MAX_LISTING_PAGES = 1000


def encode_files(files: RevisionFiles) -> list[dict[str, str]]:
    """Encode fixture files, including any manifest present in the input."""
    return [{"path": file.path, **encode_content(file.path, file.content)} for file in files.files]


def _request(backend: Backend, method: str, params: dict) -> dict:
    source = BytesIO(dump({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + b"\n")
    output = BytesIO()
    serve_streams(backend, source, output, strict=True)
    response = load(output.getvalue(), "rpc response", limit=MAX_MESSAGE_BYTES)
    require(response.get("jsonrpc") == "2.0" and response.get("id") == 1, "invalid RPC envelope")
    return response


def _check_resolution(resolved: dict, direct: ResolveResult) -> bytes:
    metadata = decode_resolve(resolved)
    require(load(metadata, "metadata") == load(direct.store_metadata, "metadata"), "RPC changed store metadata")
    expected = None if direct.store_audience is None else direct.store_audience.model_dump(by_alias=True)
    require(resolved["store"].get("audience") == expected, "RPC changed audience")
    return metadata


def _check_file(backend: Backend, address: CraftUri, file: File, download: Callable[[FileLink], bytes] | None) -> None:
    params: dict[str, object] = {"craft_uri": str(address), "path": file.path}
    if download is not None:
        params["accept"] = list(ASSET_RESPONSES)
    response = _request(backend, "crafts/assets/fetch", params)
    result = decode_asset_or_link(response.get("result"), file.path, uri=address)
    if isinstance(result, File):
        content = result.content
    else:
        require(result.size == len(file.content), "RPC changed file byte size")
        if download is None:
            raise InvalidDataError("backend contract", "RPC returned a download URL without opt-in")
        content = download(result)
        require(type(content) is bytes and len(content) == result.size, "download changed file byte size")
    require(content == file.content, "RPC changed file bytes")


def check_rpc_reads(
    backend: Backend,
    uri: CraftUri,
    missing: CraftUri,
    *,
    download: Callable[[FileLink], bytes] | None = None,
) -> None:
    """Check discovery and read/error parity on a quiescent fixture."""
    revision = check_reads(backend, uri, missing)
    expected = {"rpc.discover", "crafts/list", "crafts/search", "crafts/fetch", "crafts/assets/fetch", "stores/resolve"}
    for field, method in (
        ("publish", "crafts/publish"),
        ("update", "crafts/update"),
        ("deprecate", "crafts/deprecate"),
        ("deprecate", "crafts/undeprecate"),
        ("revoke", "crafts/revisions/revoke"),
        ("revoke", "crafts/revisions/unrevoke"),
        ("delete", "crafts/delete"),
        ("delete_revision", "crafts/revisions/delete"),
        ("search_stores", "stores/search"),
        ("whoami", "auth/whoami"),
        ("create_store", "stores/create"),
        ("update_store", "stores/update"),
    ):
        if getattr(backend.operations, field) is not None:
            expected.add(method)
        else:
            response = _request(backend, method, {})
            require(
                response.get("error", {}).get("code") == METHOD_NOT_FOUND, f"unsupported method {method} is callable"
            )
    discovery = _request(backend, "rpc.discover", {})["result"]
    names = [method["name"] for method in discovery["methods"]]
    require(
        set(names) == expected and len(names) == len(expected),
        "discovery differs from supplied operations; crafts/list and crafts/search are required",
    )
    require(discovery["openrpc"] == "1.4.1" and discovery["info"]["version"] == "0.19.0", "unexpected RPC version")
    require(decode_discovery(discovery).limits == LOCAL_LIMITS, "discovery limits differ from enforced SDK limits")
    if backend.operations.resolve is None:
        raise ValueError("check_rpc_reads requires resolve")
    direct = cast("ResolveResult", backend.operations.resolve(uri.store))
    response = _request(backend, "stores/resolve", {"store_uri": str(uri.store)})
    resolved = response["result"]
    _check_resolution(resolved, direct)
    addresses = (uri, CraftUri(uri.store, uri.id, revision.digest))

    for file in revision.files.files:
        if file.path not in {CRAFT_DOCUMENT_FILENAME, CRAFT_MANIFEST_FILENAME}:
            _check_file(backend, addresses[1], file, download)
    for address in addresses:
        response = _request(backend, "crafts/fetch", {"craft_uri": str(address)})
        raw = response.get("result")
        fetched = decode_fetch_content(raw, address, store_identity=backend.addressing.store_identity)
        require(
            fetched.index.document() == backend.operations.fetch(address).index.document(),
            "RPC changed publication index",
        )
        require(
            fetched.content.manifest.document()
            == load(revision.files.get(CRAFT_MANIFEST_FILENAME).content, CRAFT_MANIFEST_FILENAME)
            and fetched.content.metadata == revision.metadata
            and fetched.content.text == split_craft_document(revision.files.get(CRAFT_DOCUMENT_FILENAME).content)[1]
            and set(fetched.content.files.files)
            == {revision.files.get(CRAFT_DOCUMENT_FILENAME), revision.files.get(CRAFT_MANIFEST_FILENAME)},
            "RPC changed manifest, metadata or body projections",
        )
    for address, code in ((missing, 1001), (CraftUri(uri.store, uri.id, "sha256:" + "0" * 64), 1001)):
        response = _request(backend, "crafts/fetch", {"craft_uri": str(address)})
        require(response.get("error", {}).get("code") == code, "RPC changed the missing-resource error")
    _check_listing(backend, uri)
    _check_search(backend, uri)


def _list(backend: Backend, request: CraftListRequest) -> CraftListPage:
    params = {"store_uri": str(request.store), "limit": request.limit}
    params |= {"cursor": request.cursor} if request.cursor is not None else {}
    page = decode_craft_list(_request(backend, "crafts/list", params).get("result"))
    return validate_list_page(request, page, addressing=backend.addressing)


def _check_listing(backend: Backend, uri: CraftUri) -> None:
    """Walk a quiescent store one entry per page, then reject a cursor the backend never issued."""
    walked: list[tuple[str, str]] = []
    cursor = None
    for _ in range(MAX_LISTING_PAGES):
        page = _list(backend, CraftListRequest(uri.store, cursor=cursor, limit=1))
        walked.extend((entry.name, entry.uri.id) for entry in page.crafts)
        cursor = page.next_cursor
        if cursor is None:
            break
    else:
        raise InvalidDataError("backend contract", "crafts/list did not end")
    require(
        walked == sorted(set(walked)) and len({identity for _, identity in walked}) == len(walked),
        "crafts/list must list each Craft once in (name, ID) order",
    )
    require(uri.id in {identity for _, identity in walked}, "crafts/list must list the fixture Craft")
    error = _request(backend, "crafts/list", {"store_uri": str(uri.store), "cursor": "not-issued"}).get("error", {})
    require(
        error.get("code") == INVALID_PARAMS and error.get("data", {}).get("reason") == "invalid_cursor",
        "crafts/list must reject a cursor it did not issue",
    )


def _check_search(backend: Backend, uri: CraftUri) -> None:
    """Browse the fixture store; search is required of every backend."""
    result = decode_search(_request(backend, "crafts/search", {"store_uris": [str(uri.store)]}).get("result"))
    require(not result.errors, "crafts/search failed for the fixture store")
    require(uri.id in {hit.craft.uri.id for hit in result.hits}, "crafts/search browsing must return the fixture Craft")


def _contains(data: object, expected: object) -> bool:
    if isinstance(expected, dict):
        return isinstance(data, dict) and all(_contains(data.get(key), value) for key, value in expected.items())
    return data == expected


def _check_rejection(backend: Backend, method: str, params: dict, name: str, details: Mapping[str, object]) -> None:
    error = _request(backend, method, params).get("error")
    if not isinstance(error, dict):
        raise InvalidDataError("backend contract", f"{method} did not fail")
    expected = INVALID_PARAMS if name == "InvalidParameter" else next(c for c, n in ERROR_NAMES.items() if n == name)
    require(error["code"] == expected, f"{method} expected {name}, received code {error['code']}")
    data = error.get("data", {})
    require(_contains(data, details), f"{method} {name} details differ from {details}: {data}")
    require(name != "NotFound" or "reason" not in data, f"{method} NotFound carries a redundant reason")
    require("outcome" not in data, f"{method} rejection carries an outcome")


def check_rpc_rejections(
    backend: Backend, uri: CraftUri, files: RevisionFiles, by: str, absent: tuple[CraftUri, RevisionFiles]
) -> None:
    """Check error codes and details on the wire for invalid requests against a published, unpinned Craft.

    `files` must be the Craft's default revision. A resent request whose intended result holds must succeed unchanged.
    """
    absent_uri, absent_files = absent
    require(uri.digest is None and absent_uri.digest is None and absent_uri.id != uri.id, "invalid rejection fixtures")
    index = backend.operations.fetch(uri).index
    stale = "sha256:" + "0" * 64
    pinned = CraftUri(uri.store, uri.id, index.default_revision_digest)
    unlisted = CraftUri(uri.store, uri.id, stale)
    file_cases = (
        (pinned, "references/absent.md", "NotFound", {"resource": {"kind": "file"}}),
        (
            pinned,
            "craft_index.json",
            "InvalidParameter",
            {"reason": "not_in_revision", "resource": {"kind": "craft_index"}},
        ),
        (pinned, CRAFT_DOCUMENT_FILENAME, "InvalidParameter", {"reason": "invalid_value", "parameter": "/path"}),
        (pinned, CRAFT_MANIFEST_FILENAME, "InvalidParameter", {"reason": "invalid_value", "parameter": "/path"}),
        (pinned, "../README.md", "InvalidParameter", {}),
        (
            uri,
            "references/example.md",
            "InvalidParameter",
            {"reason": "craft_uri_revision_required", "resource": {"kind": "revision"}},
        ),
        (unlisted, "references/example.md", "NotFound", {"resource": {"kind": "revision"}}),
        (
            CraftUri(absent_uri.store, absent_uri.id, stale),
            "references/example.md",
            "NotFound",
            {"resource": {"kind": "craft"}},
        ),
    )
    for target, path, name, details in file_cases:
        _check_rejection(backend, "crafts/assets/fetch", {"craft_uri": str(target), "path": path}, name, details)
    body = {**encode_publication(files), "expected_revision_digest": index.default_revision_digest}
    guarded = {"expected_index_digest": stale}
    lifecycle = {"reason": "Rejected"}
    revision = prepare_revision(files, uri.id)
    require(revision.digest == index.default_revision_digest, "rejection fixture files must be the default revision")
    settled: list[tuple[str, str, dict]] = [("update", "crafts/update", {"craft_uri": str(uri), **body, **guarded})]
    resend = ("publish", "crafts/publish", {"craft_uri": str(uri), **body})
    if first_publication_holds(index, revision, by):
        settled.append(resend)
    elif backend.operations.publish is not None:
        _check_rejection(backend, resend[1], resend[2], "AlreadyExists", {})
    for field, method, params in settled:
        if getattr(backend.operations, field) is not None:
            response = _request(backend, method, params)
            require("result" in response, f"{method} whose intended result holds did not succeed: {response}")
            require(
                backend.operations.fetch(uri).index.document() == index.document(),
                f"{method} whose intended result holds changed the index",
            )
    mutations = (
        ("publish", "crafts/publish", {"craft_uri": str(pinned), **body}, "InvalidParameter", {}),
        (
            "update",
            "crafts/update",
            {"craft_uri": str(absent_uri), **encode_publication(absent_files), **guarded},
            "NotFound",
            {"resource": {"kind": "craft"}},
        ),
        (
            "deprecate",
            "crafts/deprecate",
            {"craft_uri": str(uri), **lifecycle, **guarded},
            "PreconditionFailed",
            {},
        ),
        (
            "revoke",
            "crafts/revisions/revoke",
            {"craft_uri": str(pinned), **lifecycle, **guarded},
            "PreconditionFailed",
            {},
        ),
        (
            "revoke",
            "crafts/revisions/unrevoke",
            {"craft_uri": str(unlisted), **lifecycle, "expected_index_digest": index.digest},
            "NotFound",
            {"resource": {"kind": "revision"}},
        ),
    )
    for field, method, params, name, details in mutations:
        if getattr(backend.operations, field) is not None:
            _check_rejection(backend, method, params, name, details)
    require(backend.operations.fetch(uri).index.document() == index.document(), "rejected request changed the index")
