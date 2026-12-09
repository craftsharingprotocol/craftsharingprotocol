"""Lossless codecs for the implemented Backend RPC 0.1 operations."""

import base64
import binascii
import mimetypes
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Literal, cast

from pydantic import ValidationError

from csp_sdk.backend import (
    CraftListEntry,
    CraftListPage,
    CraftListRequest,
    DeleteResult,
    FetchContentResult,
    FetchFiles,
    FetchResult,
    FileLink,
    MetadataMatch,
    MutationResult,
    ResolveResult,
    RevisionDeleteResult,
    SearchRequest,
    SearchResult,
    StoreCreateResult,
    StoreSearchHit,
    StoreSearchRequest,
)
from csp_sdk.backend.addressing import BackendAddressing
from csp_sdk.backend.audience import validate_audience
from csp_sdk.backend.contracts import MAX_FILE_BYTES, validate_browser_url
from csp_sdk.backend.validation import (
    project_content,
    validate_content_projection,
    validate_fetch_result,
    validate_store_search,
)
from csp_sdk.errors._codes import ERROR_NAMES  # noqa: F401
from csp_sdk.model import CraftIndex, parse_index
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreIdentity, StoreUri, exact_store
from csp_sdk.model.index import parse_tombstone
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    MAX_BUNDLE_BYTES,
    File,
    RevisionFiles,
    check_path,
    digest,
    inspect_manifest,
    parse_content,
    parse_manifest,
    reconstruct_revision_files,
    verify_file,
)
from csp_sdk.model.store import STORE_METADATA_FILENAME, store_metadata_digest, store_metadata_uri
from csp_sdk.rpc.search_codec import decode_result
from csp_sdk.rpc.search_schemas import LIST
from csp_sdk.version import CSP_SPEC_VERSION

# JSON strings can expand each source byte sixfold. Reserve envelope headroom
# above the maximum revision size for manifests, identities, and metadata.
MAX_MESSAGE_BYTES = 8 * MAX_BUNDLE_BYTES
MAX_BATCH_ITEMS = 64

AssetResponseForm = Literal["text", "base64", "url"]
INLINE_ASSET_RESPONSES: tuple[AssetResponseForm, ...] = ("text", "base64")
ASSET_RESPONSES: tuple[AssetResponseForm, ...] = (*INLINE_ASSET_RESPONSES, "url")


def object_value(
    value: object, required: AbstractSet[str], optional: AbstractSet[str] = frozenset()
) -> dict[str, object]:
    """Require a closed JSON object with all mandatory members."""
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - optional:
        raise InvalidDataError("rpc", "unexpected object members")
    return cast("dict[str, object]", value)


def string(value: object) -> str:
    """Require a nonempty wire string."""
    if not isinstance(value, str) or not value:
        raise InvalidDataError("rpc", "expected nonempty string")
    return value


def array(value: object) -> list[object]:
    """Require a wire array without coercion."""
    if not isinstance(value, list):
        raise InvalidDataError("rpc", "expected array")
    return value


def decode_store_search(
    value: object,
    request: StoreSearchRequest,
    *,
    addressing: BackendAddressing,
) -> tuple[StoreSearchHit, ...]:
    """Validate bounded candidate locations without treating them as resolved stores."""
    record = object_value(value, {"hits"})
    hits = []
    for item in array(record["hits"]):
        hit = object_value(item, {"store"}, {"match"})
        store = object_value(hit["store"], {"uri"}, {"browser_url"})
        match = None
        if "match" in hit:
            evidence = object_value(hit["match"], {"field", "text"})
            match = MetadataMatch(string(evidence["field"]), string(evidence["text"]))
        browser_url = string(store["browser_url"]) if "browser_url" in store else None
        hits.append(StoreSearchHit(StoreUri(string(store["uri"])), match, browser_url))
    return validate_store_search(request, tuple(hits), addressing=addressing)


def encode_store_search(hits: tuple[StoreSearchHit, ...]) -> dict:
    """Serialize typed candidates without promoting excerpts to store metadata."""
    return {
        "hits": [
            {
                "store": {
                    "uri": str(hit.store_uri),
                    **({"browser_url": hit.browser_url} if hit.browser_url is not None else {}),
                },
                **({"match": {"field": hit.match.field, "text": hit.match.text}} if hit.match is not None else {}),
            }
            for hit in hits
        ]
    }


def binary(value: object) -> bytes:
    """Decode exact bytes from a canonical Base64 string."""
    if not isinstance(value, str):
        raise InvalidDataError("rpc", "expected Base64 string")
    try:
        result = base64.b64decode(value, validate=True)
        if base64.b64encode(result).decode() != value:
            raise ValueError("noncanonical Base64")
    except (ValueError, binascii.Error) as exc:
        raise InvalidDataError("rpc", "invalid Base64") from exc
    return result


def encode_publication(files: RevisionFiles) -> dict[str, object]:
    """Encode the complete Craft document and optional assets for publication."""
    manifest = files.get(CRAFT_MANIFEST_FILENAME)
    records = inspect_manifest(manifest, digest(manifest.content)).files
    document = files.get(CRAFT_DOCUMENT_FILENAME)
    revision: dict[str, object] = {"document": document.content.decode("utf-8")}
    assets = {
        file.path: {
            **encode_content(file.path, file.content),
            "media_type": records[file.path].media_type,
            "executable": records[file.path].executable,
        }
        for file in files.files
        if file.path not in (CRAFT_MANIFEST_FILENAME, CRAFT_DOCUMENT_FILENAME)
    }
    if assets:
        revision["assets"] = assets
    return {"revision": revision}


def encode_content(path: str, content: bytes) -> dict[str, str]:
    """Expose text directly while retaining exact binary and non-UTF-8 bytes."""
    text = inline_text(path, content)
    return {"text": text} if text is not None else encode_binary(content)


def is_binary_format(path: str) -> bool:
    """Identify formats whose bytes always use a binary wire representation."""
    media_type = mimetypes.guess_type(path)[0] or ""
    return (
        media_type.startswith(("image/", "audio/", "video/", "font/"))
        and media_type != "image/svg+xml"
        and PurePosixPath(path).suffix.lower() != ".ts"
    ) or media_type in {"application/pdf", "application/zip", "application/gzip", "application/octet-stream"}


def inline_text(path: str, content: bytes) -> str | None:
    """Decode bytes eligible for the binding's inline text representation."""
    if not is_binary_format(path):
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            if all(char >= " " or char in "\t\n\r\b\f\x1b" for char in text):
                return text
    return None


def encode_binary(content: bytes) -> dict[str, str]:
    """Encode the exact bytes as canonical Base64."""
    return {"base64": base64.b64encode(content).decode("ascii")}


def decode_content(value: object) -> bytes:
    """Recover exact bytes from explicitly encoded fetch content."""
    record = object_value(value, set(), {"text", "base64"})
    if len(record) != 1:
        raise InvalidDataError("rpc.content", "exactly one of text or base64 is required")
    if "base64" in record:
        return binary(record["base64"])
    text = record["text"]
    if not isinstance(text, str):
        raise InvalidDataError("rpc.content", "expected a text string")
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidDataError("rpc.content", "text contains an unpaired surrogate") from exc


def decode_asset(value: object, path: str) -> File:
    """Decode exact file bytes. Executable state comes from the verified manifest."""
    asset = object_value(object_value(value, {"asset"})["asset"], {"size"}, {"text", "base64"})
    check_path(path)
    size = asset["size"]
    if type(size) is not int or not 0 <= size <= MAX_FILE_BYTES:
        raise InvalidDataError("rpc.file", "invalid file byte size")
    content = decode_content({key: asset[key] for key in ("text", "base64") if key in asset})
    if len(content) != size:
        raise InvalidDataError("rpc.file", "file byte size differs from content")
    return File(path, content)


def decode_asset_or_link(value: object, path: str, *, uri: CraftUri) -> File | FileLink:
    """Decode inline bytes or a temporary capability for the requested file."""
    asset = object_value(value, {"asset"})["asset"]
    if isinstance(asset, dict) and "url" in asset:
        record = object_value(asset, {"size", "url"})
        return FileLink(path, string(record["url"]), uri, cast("int", record["size"]))
    return decode_asset(value, path)


def _index(value: object, uri: CraftUri, expected_digest: object, store_identity: StoreIdentity) -> CraftIndex:
    if not isinstance(value, dict):
        raise InvalidDataError("rpc.index", "expected a Craft index object")
    index = parse_index(dump(value), uri.store, uri.id, store_identity=store_identity)
    if index.digest != expected_digest:
        raise InvalidDataError("rpc.index_digest", "index digest differs from returned state")
    return index


def _index_result(index: CraftIndex) -> dict:
    return {"index": index.document(), "index_digest": index.digest}


def project_fetch(
    result: FetchResult | FetchContentResult,
    uri: CraftUri | None = None,
    *,
    store_identity: StoreIdentity = exact_store,
) -> dict:
    """Project verified entrypoint content, manifest inventory and current Craft index."""
    requested = uri or result.uri
    if isinstance(result, FetchResult):
        result = project_content(requested, result, store_identity=store_identity)
    index, content = validate_content_projection(requested, result, store_identity=store_identity)
    return {
        "craft": {
            "revision": {
                "digest": content.digest,
                "manifest": content.manifest.document(),
                "metadata": content.metadata.document(),
                "content": {"text": content.text},
            },
            **_index_result(index),
            **({"browser_url": result.browser_url} if result.browser_url is not None else {}),
        },
    }


def decode_fetch(
    value: object,
    uri: CraftUri,
    read_file: Callable[[CraftUri, str], File],
    *,
    read_files: FetchFiles | None = None,
    store_identity: StoreIdentity = exact_store,
) -> FetchResult:
    """Retrieve and verify original revision bytes for copying and publication."""
    source = decode_fetch_source(value, uri, store_identity=store_identity)
    selected = uri.digest or source.index.default_revision_digest
    pinned = CraftUri(uri.store, uri.id, selected)
    manifest = inspect_manifest(source.files.get(CRAFT_MANIFEST_FILENAME), selected)
    found = {file.path: file for file in source.files.files}
    missing = sorted(manifest.files.keys() - found.keys())
    files = read_files(pinned, manifest, missing) if read_files else (read_file(pinned, path) for path in missing)
    for path, received in zip(missing, files, strict=True):
        if received.path != path:
            raise InvalidDataError(path, "file response differs from request")
        file = File(path, received.content, manifest.files[path].executable)
        verify_file(file, manifest)
        found[path] = file
    result = replace(source, files=RevisionFiles(tuple(found.values())))
    validate_fetch_result(uri, result, store_identity=store_identity)
    return result


def decode_fetch_source(
    value: object,
    uri: CraftUri,
    *,
    store_identity: StoreIdentity = exact_store,
) -> FetchResult:
    """Verify and return the canonical Craft document and manifest from Fetch."""
    content = decode_fetch_content(value, uri, store_identity=store_identity)
    return FetchResult(uri, content.index, content.content.files, content.browser_url)


def decode_fetch_content(
    value: object,
    uri: CraftUri,
    *,
    store_identity: StoreIdentity = exact_store,
) -> FetchContentResult:
    """Validate the Fetch response and independently verify its canonical revision documents."""
    result = object_value(
        object_value(value, {"craft"})["craft"], {"revision", "index", "index_digest"}, {"browser_url"}
    )
    revision = object_value(result["revision"], {"digest", "manifest", "metadata", "content"})
    manifest = revision["manifest"]
    if not isinstance(manifest, dict):
        raise InvalidDataError("craft.revision.manifest", "expected a Craft manifest object")
    index = _index(result["index"], uri, result["index_digest"], store_identity)
    selected = string(revision["digest"])
    if selected != (uri.digest or index.default_revision_digest) or selected not in index.revisions:
        raise InvalidDataError("craft.revision.digest", "response does not select the requested published revision")
    content = object_value(revision["content"], {"text"})
    if not isinstance(content["text"], str):
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, "missing Markdown body text")
    metadata = revision["metadata"]
    if not isinstance(metadata, dict):
        raise InvalidDataError("craft.revision.metadata", "expected a Craft metadata object")
    try:
        parsed = parse_content(
            parse_manifest(dump(manifest), selected),
            dump(metadata),
            content["text"],
            yaml_document=False,
        )
    except (UnicodeError, ValueError) as exc:
        raise InvalidDataError("craft", "invalid content projection") from exc
    if parsed.metadata.id != uri.id:
        raise InvalidDataError("craft.revision.metadata", "revision identity differs from request")
    browser_url = validate_browser_url(string(result["browser_url"]), uri.store) if "browser_url" in result else None
    return FetchContentResult(uri, index, replace(parsed, files=reconstruct_revision_files(parsed)), browser_url)


def project_mutation(result: MutationResult, *, content: bool) -> dict:
    """Project mutation state for application output."""
    document = _index_result(result.index)
    document["index"].pop("csp_spec")
    if content:
        document["revision"] = result.revision
        if result.browser_url is not None:
            document["browser_url"] = result.browser_url
    return document


def project_deletion(result: DeleteResult | RevisionDeleteResult) -> dict:
    """Project the committed deletion index for application output."""
    document: dict = {"index": _index_entry(result)}
    if isinstance(result, RevisionDeleteResult):
        document["index_digest"] = result.index.digest
    return document


def _index_entry(result: DeleteResult | RevisionDeleteResult) -> dict:
    document = result.index.document()
    document.pop("csp_spec")
    return document


def encode_mutation(
    result: MutationResult, *, store_identity: StoreIdentity = exact_store, publication: bool = False
) -> dict:
    """Encode the committed index and its digest."""
    craft = _index_result(result.index)
    if publication and result.browser_url is not None:
        craft["browser_url"] = result.browser_url
    response = {"craft": craft}
    decoded = decode_mutation(response, result.uri, store_identity=store_identity, publication=publication)
    if decoded.revision != result.revision:
        raise InvalidDataError("rpc.index", "committed index does not select the acknowledged revision")
    return response


def decode_mutation(
    value: object, uri: CraftUri, *, store_identity: StoreIdentity = exact_store, publication: bool = False
) -> MutationResult:
    """Validate the committed index and selected revision in a mutation acknowledgement."""
    result = object_value(
        object_value(value, {"craft"})["craft"], {"index", "index_digest"}, {"browser_url"} if publication else set()
    )
    index = _index(result["index"], uri, result["index_digest"], store_identity)
    selected = uri.digest or index.default_revision_digest
    if selected not in index.revisions:
        raise InvalidDataError("rpc.index", "selected revision differs from request")
    browser_url = validate_browser_url(string(result["browser_url"]), uri.store) if "browser_url" in result else None
    return MutationResult(uri, selected, index, browser_url)


def encode_deletion(result: DeleteResult) -> dict:
    """Encode the committed Craft tombstone."""
    value = {"craft": {"tombstone": result.index.document()}}
    decode_deletion(value, result.uri)
    return value


def decode_deletion(value: object, uri: CraftUri) -> DeleteResult:
    """Validate a deletion acknowledgement against the requested Craft."""
    tombstone = object_value(object_value(value, {"craft"})["craft"], {"tombstone"})["tombstone"]
    if not isinstance(tombstone, dict) or uri.digest is not None:
        raise InvalidDataError("rpc.tombstone", "expected a tombstone for an unpinned Craft")
    return DeleteResult(uri, parse_tombstone(dump(tombstone), uri.id))


def encode_revision_deletion(result: RevisionDeleteResult, *, store_identity: StoreIdentity = exact_store) -> dict:
    """Encode the committed index of a revision deletion."""
    value = {"craft": _index_result(result.index)}
    decode_revision_deletion(value, result.uri, store_identity=store_identity)
    return value


def decode_revision_deletion(
    value: object, uri: CraftUri, *, store_identity: StoreIdentity = exact_store
) -> RevisionDeleteResult:
    """Validate that the acknowledged index records the requested revision as deleted."""
    if uri.digest is None:
        raise InvalidDataError("rpc.index", "revision deletion requires a pinned CraftUri")
    index = decode_mutation(value, uri, store_identity=store_identity).index
    if index.revisions[uri.digest].deleted is None:
        raise InvalidDataError("rpc.index", "acknowledged index does not delete the requested revision")
    return RevisionDeleteResult(uri, index)


def encode_search(request: SearchRequest) -> dict[str, object]:
    """Encode explicit matching semantics and optional exact filters."""
    result: dict[str, object] = {}
    if request.limit != SearchRequest().limit:
        result["limit"] = request.limit
    if request.target != SearchRequest().target:
        result["target"] = request.target
    if request.stores is not None:
        result["store_uris"] = [str(store) for store in request.stores]
    if request.query is not None:
        result["query"] = {
            "text": request.query.text,
            **({"match": request.query.match} if request.query.match != "keywords" else {}),
            **({"case_sensitive": True} if request.query.case_sensitive else {}),
        }
    filters = {name: value for name in ("author", "kind", "tag") if (value := getattr(request, name)) is not None}
    if request.craft_id is not None:
        filters["id"] = request.craft_id
    if filters:
        result["filters"] = filters
    return result


def encode_craft_list(request: CraftListRequest) -> dict[str, object]:
    """Encode a page request, omitting unset options."""
    params: dict[str, object] = {"store_uri": str(request.store), "limit": request.limit}
    if request.cursor is not None:
        params["cursor"] = request.cursor
    return params


def decode_craft_list(value: object) -> CraftListPage:
    """Decode Craft entries and the opaque continuation."""
    try:
        parsed = LIST.validate_python(value)
        crafts = tuple(
            CraftListEntry(
                name=entry.revision.metadata.name,
                uri=CraftUri.parse(entry.uri),
                default_revision_digest=entry.revision.digest,
                updated_at=entry.updated_at,
                kinds=tuple(entry.revision.metadata.kinds),
                deprecated=entry.deprecated,
                default_revision_revoked=entry.default_revision_revoked,
                browser_url=entry.browser_url,
            )
            for entry in parsed.crafts
        )
        return CraftListPage(crafts, parsed.next_cursor)
    except (ValidationError, CspError, ValueError) as exc:
        raise InvalidDataError("crafts/list", "invalid Craft page") from exc


def decode_search(value: object) -> SearchResult:
    """Decode bounded evidence using the shared strict search schema."""
    return decode_result(value)


def encode_store_create(result: StoreCreateResult) -> dict:
    """Serialize the created store identity, metadata digest, and audience."""
    return {
        "store": {
            "uri": str(result.store_uri),
            "metadata_digest": result.store_metadata_digest,
            "audience": result.store_audience.model_dump(mode="json", by_alias=True),
            **({"browser_url": result.browser_url} if result.browser_url is not None else {}),
        }
    }


def encode_store_update(metadata_digest: str) -> dict:
    """Serialize the committed store metadata digest."""
    return {"store": {"metadata_digest": metadata_digest}}


def encode_resolve(result: ResolveResult, *, include_document_version: bool = False) -> dict:
    """Encode verified store metadata, its digest and audience scope for RPC output."""
    metadata = load(result.store_metadata, STORE_METADATA_FILENAME)
    if not include_document_version:
        metadata.pop("csp_spec", None)
    return {
        "store": {
            "metadata": metadata,
            "metadata_digest": result.store_metadata_digest,
            **(
                {"audience": result.store_audience.model_dump(by_alias=True)}
                if result.store_audience is not None
                else {}
            ),
            **({"browser_url": result.browser_url} if result.browser_url is not None else {}),
        }
    }


def decode_resolve(value: object) -> bytes:
    """Validate resolved JSON and serialize metadata for the byte-oriented client boundary."""
    result = object_value(value, {"store"})
    store = object_value(result["store"], {"metadata", "metadata_digest"}, {"audience", "browser_url"})
    if "audience" in store:
        validate_audience(store["audience"])
    metadata = _store_metadata(store["metadata"])
    if store["metadata_digest"] != store_metadata_digest(metadata):
        raise InvalidDataError("rpc.store.metadata_digest", "digest differs from resolved metadata")
    if "browser_url" in store:
        validate_browser_url(string(store["browser_url"]), store_metadata_uri(metadata))
    return metadata


def _store_metadata(value: object) -> bytes:
    if not isinstance(value, dict):
        raise InvalidDataError("rpc.store.metadata", "expected a JSON object")
    if "csp_spec" in value:
        raise InvalidDataError("rpc.store.metadata", "the binding defines the metadata version")
    try:
        metadata = dump({"csp_spec": CSP_SPEC_VERSION, **value})
    except (CspError, TypeError, ValueError) as exc:
        raise InvalidDataError("rpc.store.metadata", "invalid JSON metadata") from exc
    store_metadata_uri(metadata)
    return metadata
