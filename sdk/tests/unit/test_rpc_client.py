"""The existing verified Client checks independent wire peers' operation results."""

import base64
import json
import subprocess
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from helpers import (
    ID,
    LATER,
    OTHER_ID,
    assert_reaped,
    build_revision,
    fetch_projection,
    file_responses,
    registration,
    response,
    store_metadata,
)

from csp_sdk.backend import FetchResult, LifecycleChange, LifecycleClear, UriPrefixAddressing
from csp_sdk.client import MemoryIndexState, connect_stdio
from csp_sdk.client.stdio import RpcPublisher, RpcUpdater, rpc_whoami
from csp_sdk.errors import MissingRequiredMethodError, OperationError, TransportError, UnsupportedSchemeError
from csp_sdk.model import Deprecation, Revocation, UserUri, encode_index
from csp_sdk.model.errors import IntegrityError, InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.revision import File, verify_revision
from csp_sdk.model.store import store_metadata_digest
from csp_sdk.rpc.wire import (
    decode_content,
    decode_fetch,
    decode_mutation,
    decode_resolve,
    encode_content,
)

STORE = StoreUri("csp+demo://team/knowledge")
URI = CraftUri(STORE, ID)


def test_rpc_whoami_sends_the_normalized_prefix() -> None:
    """A registration rejects an out-of-scope prefix before sending a request."""
    session = Mock()
    session.registration.addressing = UriPrefixAddressing("csp+demo://team/")
    session.request.return_value = {"user_uri": "example.org/alice"}

    assert rpc_whoami(session, "CSP+DEMO://team/know") == "example.org/alice"
    session.request.assert_called_once_with("auth/whoami", {"store_uri_prefix": "csp+demo://team/know"})
    session.request.reset_mock()
    with pytest.raises(UnsupportedSchemeError):
        rpc_whoami(session, "csp+demo://other/")
    session.request.assert_not_called()


def resolution(result: FetchResult) -> dict[str, object]:
    """Build an independent Resolve envelope from known validated fixture data."""
    return {
        "store": {
            "metadata": {
                key: value for key, value in json.loads(store_metadata(result.uri.store)).items() if key != "csp_spec"
            },
            "audience": {"scope": "personal"},
            "metadata_digest": store_metadata_digest(store_metadata(result.uri.store)),
        },
    }


def fixture_peer(tmp_path: Path, responses: dict[str, object]) -> str:
    """Write raw response documents for a separate process to serve."""
    path = tmp_path / "responses.json"
    path.write_text(json.dumps(responses))
    return f"fixture:{path}"


def test_content_uses_one_fetch_rpc_without_original_control_files(tmp_path: Path) -> None:
    """Entrypoint use accepts validated projections from the registered backend."""
    result = response(STORE)
    mode = fixture_peer(tmp_path, {"crafts/fetch": fetch_projection(result)})
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        content = client.fetch_content(URI).for_use()
        assert content.metadata.id == ID
        assert content.text == "Retry carefully.\n"
        assert content.digest == result.index.default_revision_digest
        assert content.files.files == ()
        assert content.materialize().get("craft_manifest.json")
    assert (tmp_path / "requests").read_text().splitlines() == ["rpc.discover", "stores/resolve", "crafts/fetch"]


def test_same_client_verifies_another_scheme_over_stdio(
    tmp_path: Path, children: list[subprocess.Popen[bytes]]
) -> None:
    """A non-GitHub backend verifies a canonical revision from a single Fetch response."""
    result = response(STORE)
    mode = fixture_peer(tmp_path, {"crafts/fetch": fetch_projection(result)})
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        fetched = client.fetch(URI)
        assert fetched.for_use().digest == result.index.default_revision_digest
        assert fetched.for_use().metadata.id == ID
    assert (tmp_path / "requests").read_text().splitlines() == ["rpc.discover", "stores/resolve", "crafts/fetch"]
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize("replacement", [None, "replacement"])
@pytest.mark.parametrize("operation", ["deprecate", "revoke"])
def test_lifecycle_wire_state_is_preserved(tmp_path: Path, operation: str, replacement: str | None) -> None:
    """Set lifecycle state with optional replacement using hyphenated wire fields."""
    result = response(STORE)
    replacement_uri = (CraftUri(STORE, OTHER_ID),) if replacement else ()
    uri = URI if operation == "deprecate" else CraftUri(STORE, ID, result.index.default_revision_digest)
    state_type = Deprecation if operation == "deprecate" else Revocation
    state = state_type(LATER, UserUri("github.com/alice"), "Review required", replacement_uri)
    request = LifecycleChange("Review required", replacement_uri)
    document = result.index.document()
    document["updated_at"] = LATER
    if operation == "deprecate":
        document["deprecated"] = state.document()
    else:
        document["revisions"][result.index.default_revision_digest]["revoked"] = state.document()
    method = "crafts/deprecate" if operation == "deprecate" else "crafts/revisions/revoke"
    mode = fixture_peer(
        tmp_path,
        {
            "stores/resolve": resolution(result),
            "crafts/fetch": fetch_projection(result),
            "crafts/assets/fetch": file_responses(result.files),
            method: {
                "craft": {
                    "index": document,
                    "index_digest": encode_index(document, STORE).digest,
                }
            },
        },
    )
    with connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client:
        concern = client.deprecator if operation == "deprecate" else client.revoker
        assert concern is not None
        updated = getattr(concern, operation)(uri, request, result.index.digest)
        assert updated.index.document() == document
        inverse = "crafts/undeprecate" if operation == "deprecate" else "crafts/revisions/unrevoke"
        with pytest.raises(MissingRequiredMethodError, match=inverse):
            getattr(concern, operation)(uri, LifecycleClear("Review complete"), updated.index.digest)
    sent_calls = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    assert [call["method"] for call in sent_calls[:3]] == [
        "rpc.discover",
        "stores/resolve",
        "crafts/fetch",
    ]
    sent = sent_calls[-1]
    assert sent["method"] == method
    assert sent["params"] == {
        "craft_uri": str(uri),
        "expected_index_digest": result.index.digest,
        **request.document(),
    }


@pytest.mark.parametrize(
    "fault",
    [
        "scalar-index",
        "missing-id",
        "legacy-revision",
        "missing-digest",
        "unexpected-field",
        "rewritten-history",
        "missing-source",
        "changed-source",
        "unexpected-source",
    ],
)
def test_invalid_publication_acknowledgement_is_retryable(
    tmp_path: Path, fault: str, children: list[subprocess.Popen[bytes]]
) -> None:
    """Malformed or contradictory success is a retryable failure, never a final rejection."""
    result = response(STORE)
    source = CraftUri(StoreUri("csp+demo://team/upstream"), ID, result.index.default_revision_digest)
    requested_source = source if fault in {"missing-source", "changed-source"} else None
    index = result.index.document()
    if requested_source is not None:
        index["revisions"][result.index.default_revision_digest]["source"] = str(requested_source)
        result = replace(result, index=encode_index(index, STORE))
    result_document: dict[str, object] = {
        "index": result.index.document(),
        "index_digest": result.index.digest,
    }
    changes = {
        "scalar-index": {"index": 1},
        "missing-id": {"index": {}},
        "legacy-revision": {"revision": {"digest": result.index.default_revision_digest}},
        "unexpected-field": {"unexpected": True},
    }
    result_document.update(changes.get(fault, {}))
    if fault == "missing-digest":
        del result_document["index_digest"]
    if fault in {"missing-source", "changed-source", "unexpected-source"}:
        publication = result_document["index"]["revisions"][result.index.default_revision_digest]
        if fault == "missing-source":
            del publication["source"]
        else:
            publication["source"] = str(replace(source, store=StoreUri("csp+demo://team/other")))
        result_document["index_digest"] = encode_index(result_document["index"], STORE).digest
    state = MemoryIndexState()
    if fault == "rewritten-history":
        previous = result.index.document()
        previous["revisions"]["sha256:" + "b" * 64] = {
            "published_at": previous["updated_at"],
            "by": "github.com/alice",
        }
        state.accept(STORE, encode_index(previous, STORE))
    observed = state.get(STORE, ID)
    mode = fixture_peer(tmp_path, {"crafts/publish": {"craft": result_document}})
    with connect_stdio({"demo": registration(tmp_path, mode)}, state) as client:
        assert client.publisher is not None
        with pytest.raises(OperationError) as error:
            client.publisher.publish(URI, result.files, requested_source)
        assert (error.value.code, error.value.retryable) == ("TransportError", True)
    assert state.get(STORE, ID) == observed
    resolves = ["stores/resolve"] * (2 if requested_source is not None else 1)
    assert (tmp_path / "requests").read_text().splitlines() == ["rpc.discover", *resolves, "crafts/publish"]
    assert_reaped(tmp_path, children)


@pytest.mark.parametrize("method", ["publish", "update"])
def test_publication_acknowledgement_must_select_the_submitted_revision(method: str) -> None:
    """A valid index and digest can still acknowledge the wrong default revision."""
    original = response(STORE)
    files, submitted = build_revision(extra=(File("references/alternate.txt", b"New revision"),))
    assert submitted != original.index.default_revision_digest
    session = Mock()
    session.registration.addressing = UriPrefixAddressing("csp+demo://team/")
    session.request.return_value = {
        "craft": {"index": original.index.document(), "index_digest": original.index.digest}
    }
    call = (
        partial(RpcPublisher(session).publish, URI, files)
        if method == "publish"
        else partial(RpcUpdater(session).update, URI, files, original.index.digest)
    )
    with pytest.raises(TransportError):
        call()
    assert session.request.call_args.args[0] == f"crafts/{method}"
    assert session.request.call_args.args[1]["expected_revision_digest"] == submitted
    session.close.assert_called_once()


@pytest.mark.parametrize("value", [None, [], 1, {}, {"id": 1}])
def test_malformed_wire_index_has_model_error(value: object) -> None:
    """Malformed index containers cannot leak TypeError or KeyError through fetch decoding."""
    result = response(STORE)
    projected = fetch_projection(result)
    projected["craft"]["index"] = value
    with pytest.raises(InvalidDataError):
        decode_fetch(projected, URI, lambda _uri, path: result.files.get(path))


@pytest.mark.parametrize("version", [None, "0.2.0"])
def test_wire_index_requires_supported_document_version(version: str | None) -> None:
    """A write acknowledgement must include a supported version of the stored index."""
    result = response(STORE)
    index = result.index.document()
    if version is None:
        del index["csp_spec"]
    else:
        index["csp_spec"] = version
    with pytest.raises(InvalidDataError):
        decode_mutation({"craft": {"index": index, "index_digest": result.index.digest}}, URI)


def test_resolution_decoder_preserves_wire_uri() -> None:
    """The wire decoder leaves registration checks to the connected client."""
    other = StoreUri("csp+other://team/knowledge")
    assert json.loads(decode_resolve(resolution(response(other))))["uri"] == str(other)


@pytest.mark.parametrize(
    "content",
    [
        {},
        None,
        [],
        '{"csp_spec":"0.19.0"}',
        {"text": None},
        {"text": 42},
        {"text": "\ud800"},
        {"base64": "e30="},
        {"text": "{}", "base64": "e30="},
        {"text": "{}", "media_type": "application/json"},
        {"contentBase64": "e30=", "media_type": "application/json"},
        {"text": "not JSON"},
        {"text": "[]"},
    ],
)
def test_resolve_rejects_non_object_or_invalid_json_metadata(content: object) -> None:
    """Metadata requires a valid model object without a content wrapper."""
    value = resolution(response(STORE))
    value["store"]["metadata"] = content
    with pytest.raises(InvalidDataError):
        decode_resolve(value)


@pytest.mark.parametrize(
    ("field", "extra"),
    [("catalog", {}), ("entries", []), ("metadata_digest", "sha256:" + "0" * 64), ("craft_count", 0)],
)
def test_resolve_rejects_extra_fields(field: str, extra: object) -> None:
    """Resolution rejects obsolete members and mismatched metadata digests."""
    value = resolution(response(STORE))
    value["store"][field] = extra
    with pytest.raises(InvalidDataError):
        decode_resolve(value)


@pytest.mark.parametrize("legacy", ["base64", "flat"])
def test_resolve_rejects_legacy_metadata_field(legacy: str) -> None:
    """Resolution requires the nested store object and inline metadata."""
    value = resolution(response(STORE))
    if legacy == "flat":
        store = value["store"]
        value = {"store_metadata": store["metadata"], "store_metadata_digest": store["metadata_digest"]}
    else:
        value["store"].pop("metadata")
        value["store"]["storeMetadataBase64"] = base64.b64encode(store_metadata(STORE)).decode()
    with pytest.raises(InvalidDataError):
        decode_resolve(value)


def test_mutation_codec_preserves_committed_index() -> None:
    """A mutation acknowledgement preserves its committed index and selected revision."""
    result = response(STORE)
    decoded = decode_mutation(
        {
            "craft": {
                "index": result.index.document(),
                "index_digest": result.index.digest,
            }
        },
        URI,
    )
    assert decoded.index.digest == result.index.digest
    assert decoded.revision == result.index.default_revision_digest
    assert decoded.uri == URI


@pytest.mark.parametrize("operation", ["fetch", "mutation"])
def test_wire_rejects_index_digest_mismatch(operation: str) -> None:
    """An acknowledgement cannot substitute an unrelated conditional-write token."""
    result = response(STORE)
    value = {"index": result.index.document(), "index_digest": "sha256:" + "0" * 64}
    if operation == "fetch":
        decode = partial(
            decode_fetch,
            {"craft": {**fetch_projection(result)["craft"], "index_digest": value["index_digest"]}},
            URI,
            lambda _uri, path: result.files.get(path),
        )
    else:
        decode = partial(decode_mutation, {"craft": value}, URI)
    with pytest.raises(InvalidDataError, match="index digest differs"):
        decode()


@pytest.mark.parametrize("count", [0, 1, 2])
def test_single_read_rejects_legacy_array_envelope(tmp_path: Path, count: int) -> None:
    """A single-resource result cannot use the legacy array envelope."""
    result = response(STORE)
    mode = fixture_peer(tmp_path, {"crafts/fetch": {"crafts": [fetch_projection(result)] * count}})
    with (
        connect_stdio({"demo": registration(tmp_path, mode)}, MemoryIndexState()) as client,
        pytest.raises(InvalidDataError),
    ):
        client.fetch(URI)


@pytest.mark.parametrize(
    "path",
    [
        "source.py",
        "source.ts",
        "config.yml",
        "settings.toml",
        "run.log",
        "data.json",
        "data.xml",
        "notes.txt",
        "diagram.svg",
        "unknown",
    ],
)
@pytest.mark.parametrize(
    "text", ["", "hello\r\nworld\n", "\ufeffcafe\u0301\t雪\n", "\x1b[31merror\x1b[0m\n", '{"value": "quoted"}\n']
)
def test_fetch_exposes_utf8_text(path: str, text: str) -> None:
    """Text formats remain readable without normalizing their original bytes."""
    encoded = encode_content(path, text.encode("utf-8"))
    assert encoded == {"text": text}
    assert decode_content(encoded) == text.encode("utf-8")


@pytest.mark.parametrize("path", ["picture.png", "report.pdf", "speech.mp3", "movie.mp4", "archive.zip", "payload.bin"])
def test_binary_formats_use_base64(path: str) -> None:
    """Known binary formats use Base64 even when a file contains only ASCII bytes."""
    raw = b"ASCII bytes in a binary format"
    encoded = encode_content(path, raw)
    assert set(encoded) == {"base64"}
    assert base64.b64decode(encoded["base64"], validate=True) == raw
    assert decode_content(encoded) == raw


@pytest.mark.parametrize("raw", [b"\xff\xfeA\x00", b"caf\xe9", b"\x00\x01\x02"])
def test_non_utf8_and_binary_content_preserves_bytes(raw: bytes) -> None:
    """Unknown formats and legacy text encodings remain lossless."""
    encoded = encode_content("unknown", raw)
    assert set(encoded) == {"base64"}
    assert decode_content(encoded) == raw


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"text": "", "base64": ""},
        {"text": None},
        {"base64": None},
        {"text": 42},
        {"base64": 42},
        {"text": "\ud800"},
        {"base64": "not base64"},
        {"base64": "YQ==\n"},
        {"base64": "YR=="},
        {"encoding": "utf-8", "content": "legacy representation"},
        {"text": "ok", "encoding": "utf-8"},
        {"utf8": "unknown field"},
    ],
)
def test_fetch_rejects_ambiguous_or_malformed_encoding(value: object) -> None:
    """Invalid encodings cannot silently alter the bytes used for verification."""
    with pytest.raises(InvalidDataError):
        decode_content(value)


def test_mixed_fetch_hydrates_every_file_and_preserves_modes() -> None:
    """Complete decoding verifies text, binary and executable attachments."""
    files, selected = build_revision(
        extra=(
            File("references/run.sh", b"#!/bin/sh\r\necho ok\r\n", executable=True),
            File("references/image.png", b"\x89PNG\r\n\x1a\n\x00\xff"),
            File("references/data.txt", b"executable data", executable=True),
            File("references/plain.sh", b"echo plain\n"),
            File("references/LICENSE", b"License text\n"),
        )
    )
    original = response(STORE)
    document = original.index.document()
    document["revisions"] = {selected: document["revisions"][document["default_revision_digest"]]}
    document["default_revision_digest"] = selected
    result = replace(original, files=files, index=encode_index(document, STORE))
    projected = fetch_projection(result)
    assert "references/LICENSE" in projected["craft"]["revision"]["manifest"]["assets"]
    reads = []

    def read_file(uri: CraftUri, path: str) -> File:
        reads.append((uri, path))
        return replace(files.get(path), executable=False)

    decoded = decode_fetch(projected, URI, read_file)
    assert {file.path: file for file in decoded.files.files} == {file.path: file for file in files.files}
    assert verify_revision(decoded.files, selected).digest == selected
    assert all(uri == CraftUri(STORE, ID, selected) for uri, _ in reads)
    assert {path for _, path in reads} == {file.path for file in files.files} - {"CRAFT.md", "craft_manifest.json"}


@pytest.mark.parametrize(
    "fault",
    ["unlisted-file", "wire-executable", "metadata", "entrypoint", "size", "media_type", "text", "duplicate-file"],
)
def test_fetch_rejects_projection_mismatch(fault: str) -> None:
    """Metadata and content projections must agree with the complete verified bytes."""
    result = response(STORE)
    projected = fetch_projection(result)
    content = projected["craft"]["revision"]["content"]
    record = projected["craft"]["revision"]["manifest"]["craft_document"]
    if fault == "unlisted-file":
        projected["craft"]["revision"]["manifest"]["assets"] = {
            "references/extra.txt": {**record, "executable": False, "media_type": "text/plain"}
        }
    elif fault == "wire-executable":
        record["executable"] = True
    elif fault == "metadata":
        projected["craft"]["revision"]["metadata"]["description"] = "Forged description"
    elif fault == "entrypoint":
        content["entrypoint"] = "references/other.md"
    elif fault == "duplicate-file":
        content["files"] = [dict(record)]
    elif fault == "size":
        record["size"] += 1
    elif fault == "media_type":
        record["media_type"] = "text/plain"
    else:
        content["text"] += "Extra instructions"
    with pytest.raises((InvalidDataError, IntegrityError)):
        decode_fetch(projected, URI, lambda _uri, path: result.files.get(path))


@pytest.mark.parametrize(
    "fault", ["missing-manifest", "string-manifest", "invalid_utf8", "manifest-utf8", "store_metadata"]
)
def test_fetch_rejects_invalid_inline_control_documents(fault: str) -> None:
    """Control documents retain original UTF-8 bytes and Fetch rejects extra store metadata."""
    result = response(STORE)
    projected = fetch_projection(result)
    if fault == "missing-manifest":
        projected["craft"]["revision"].pop("manifest")
    elif fault == "string-manifest":
        projected["craft"]["revision"]["manifest"] = json.dumps(projected["craft"]["revision"]["manifest"])
    elif fault == "invalid_utf8":
        projected["craft"]["revision"]["content"]["text"] = "\ud800"
    elif fault == "manifest-utf8":
        projected["craft"]["revision"]["manifest"]["assets"] = {
            "\ud800": {
                **projected["craft"]["revision"]["manifest"]["craft_document"],
                "media_type": "text/plain",
                "executable": False,
            }
        }
    else:
        projected["store_metadata"] = {"uri": "csp+https://github.com/other/store"}
    with pytest.raises(InvalidDataError):
        decode_fetch(projected, URI, lambda _uri, path: result.files.get(path))


def test_empty_base64_content_preserves_empty_bytes() -> None:
    """An empty encoded file is distinguished by field presence."""
    assert encode_content("empty.bin", b"") == {"base64": ""}
    assert decode_content({"base64": ""}) == b""
