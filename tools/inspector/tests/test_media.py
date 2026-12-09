"""Verify preview loading across the authenticated HTTP and file-delivery boundaries."""

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from csp_sdk.backend import FetchResult, UriPrefixAddressing
from csp_sdk.client import StdioRegistration
from csp_sdk.client.transport import StdioSession
from csp_sdk.model import encode_index
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import (
    CRAFT_MANIFEST_FILENAME,
    File,
    RevisionFiles,
    build_revision,
    digest,
    inspect_manifest,
)
from csp_sdk.rpc._requests import Publish
from csp_sdk.rpc.wire import encode_content, project_fetch

from csp_inspector.discovery import Discovery
from csp_inspector.downloads import InspectorDownload
from csp_inspector.examples import ExampleProvider, build_examples
from csp_inspector.media import PREVIEW_TYPES, _media_signature
from csp_inspector.server import handler_for


@pytest.mark.parametrize("delivery", ["inline", "url"])
@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        ("image/png", b"\x89PNG\r\n\x1a\n\xffimage"),
        ("video/mp4", b"\x00\x00\x00\x18ftypisom\xffvideo"),
        ("audio/mpeg", b"ID3\xffaudio"),
        ("application/pdf", b"%PDF-1.7\n\xffdocument"),
    ],
)
def test_preview_returns_verified_bytes(delivery: str, media_type: str, content: bytes) -> None:
    _preview_request(media_type, content, delivery=delivery)


def test_preview_without_downloader_requests_inline_bytes() -> None:
    _preview_request("image/png", b"\x89PNG\r\n\x1a\n\xffimage", case="no-downloader")


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("unsupported", "not supported"),
        ("svg", "not supported"),
        ("html", "not supported"),
        ("signature", "declared media type"),
        ("file-hash", "does not match manifest"),
        ("manifest-hash", "digest"),
        ("link-size", "download size differs"),
        ("download-hash", "does not match manifest"),
        ("unsolicited-url", "Restart Inspector with `--download-origin` or `--download-root`"),
        ("unpinned", "pinned revision"),
        ("missing-file", "not in the pinned manifest"),
        ("bad-token", "forbidden"),
        ("bad-origin", "forbidden"),
        ("unknown-field", "unexpected object members"),
        ("unadvertised", "not advertised"),
        ("invalid-confirm", "confirmation must be a boolean"),
    ],
)
def test_preview_refuses_unsupported_unverified_or_untrusted_content(case: str, message: str) -> None:
    _preview_request("image/png", b"\x89PNG\r\n\x1a\n\xffimage", case=case, expected_error=message)


@pytest.mark.parametrize("size", [9_999_999, 10_000_000, 10_000_001])
def test_automatic_preview_uses_verified_size_before_fetching_payload(size: int) -> None:
    content = b"\x89PNG\r\n\x1a\n" + b"\xff" * (size - 8)
    _preview_request("image/png", content, delivery="url", expected_error="confirmation" if size > 10_000_000 else None)


def test_large_preview_downloads_only_after_confirmation() -> None:
    _preview_request("image/png", b"\x89PNG\r\n\x1a\n" + b"\xff" * 10_000_000, delivery="url", case="confirmed")


def _preview_request(
    media_type: str,
    content: bytes,
    *,
    delivery: str = "inline",
    case: str = "valid",
    expected_error: str | None = None,
) -> None:
    request_draft = build_examples({"crafts/publish": ()})["crafts/publish"]
    request_draft["craft_uri"] = request_draft["craft_uri"].replace("<store_uri>", "csp+demo://example/store")
    publication = Publish.model_validate(request_draft)
    original = publication.revision.build().files
    manifest = inspect_manifest(
        original.get(CRAFT_MANIFEST_FILENAME), digest(original.get(CRAFT_MANIFEST_FILENAME).content)
    )
    path = "content/preview.bin"
    if case in {"unsupported", "svg", "html"}:
        media_type = {"unsupported": "application/octet-stream", "svg": "image/svg+xml", "html": "text/html"}[case]
    if case == "signature":
        content = b"<html>not an image</html>"
    revision = build_revision(
        RevisionFiles(
            (*[file for file in original.files if file.path != CRAFT_MANIFEST_FILENAME], File(path, content))
        ),
        media_types={**{key: record.media_type for key, record in manifest.files.items()}, path: media_type},
    )
    uri = CraftUri.parse(publication.craft)
    uri = CraftUri(uri.store, uri.id, revision.digest)
    session = Mock(
        spec=StdioSession,
        registration=StdioRegistration(addressing=UriPrefixAddressing("csp+demo://"), command=("backend",)),
    )
    calls = []
    has_downloader = case not in {"no-downloader", "unsolicited-url"}

    stamp = "2026-09-21T13:07:00.000Z"
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": uri.id,
            "default_revision_digest": revision.digest,
            "updated_at": stamp,
            "revisions": {revision.digest: {"by": "example.com/alice", "published_at": stamp}},
        },
        uri.store,
    )

    def request(method: str, params: dict) -> dict:
        if method == "crafts/fetch":
            calls.append(method)
            assert params == {"craft_uri": str(uri)}
            result = project_fetch(FetchResult(uri, index, revision.files))
            if case == "manifest-hash":
                result["craft"]["revision"]["manifest"]["assets"][path]["size"] += 1
            return result
        assert method == "crafts/assets/fetch"
        calls.append(params["path"])
        assert params.get("accept") == (["text", "base64", "url"] if has_downloader else None)
        file = revision.files.get(params["path"])
        data = file.content
        if case == "file-hash" and file.path == path:
            data = b"\x00" * len(data)
        size = len(data)
        if file.path == path and (delivery == "url" or case in {"link-size", "download-hash", "unsolicited-url"}):
            if case == "link-size":
                size += 1
            return {"asset": {"size": size, "url": "https://storage.example/object?temporary=capability"}}
        return {"asset": {"size": size, **encode_content(file.path, data)}}

    session.request.side_effect = request
    download = Mock(return_value=b"\x00" * len(content) if case == "download-hash" else content)
    methods: dict[str, tuple[str, ...]] = (
        {} if case == "unadvertised" else {"crafts/assets/fetch": ("craft_uri", "path")}
    )
    provider = ExampleProvider(session, methods, Mock(), None)
    handler = handler_for(
        session,
        Discovery(methods, {}, {}),
        "token",
        provider,
        download=InspectorDownload(download if has_downloader else None),
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        root = f"http://127.0.0.1:{server.server_port}"
        fields: dict[str, object] = {
            "craft_uri": str(CraftUri(uri.store, uri.id)) if case == "unpinned" else str(uri),
            "path": "content/missing" if case == "missing-file" else path,
        }
        if case == "unknown-field":
            fields["url"] = "https://attacker.example"
        if case in {"invalid-confirm", "confirmed"}:
            fields["confirm"] = "yes" if case == "invalid-confirm" else True
        outgoing = Request(
            root + "/api/file-preview",
            json.dumps(fields).encode(),
            headers={
                "Content-Type": "application/json",
                "X-CSP-Inspector-Token": "wrong" if case == "bad-token" else "token",
                "Origin": "https://attacker.example" if case == "bad-origin" else root,
            },
        )
        try:
            if expected_error:
                with pytest.raises(HTTPError) as caught:
                    urlopen(outgoing)
                if expected_error == "confirmation":
                    assert caught.value.code == 413
                    assert json.load(caught.value) == {"size": len(content)}
                    assert calls == ["crafts/fetch"]
                else:
                    assert caught.value.code == (403 if case in {"bad-token", "bad-origin"} else 400)
                    assert expected_error in json.load(caught.value)["inspector_error"]["message"]
            else:
                with urlopen(outgoing) as response:
                    assert response.read() == content
                    assert response.headers["Content-Type"] == media_type
                    assert response.headers["X-Content-Type-Options"] == "nosniff"
                    assert response.headers["Cache-Control"] == "no-store"
                assert calls == ["crafts/fetch", path]
            if case in {"unsupported", "svg", "html", "manifest-hash", "missing-file"}:
                assert calls == ["crafts/fetch"]
            if case in {"bad-token", "bad-origin", "unknown-field", "unpinned", "unadvertised", "invalid-confirm"}:
                assert calls == []
            if case not in {"download-hash"} and (delivery == "inline" or expected_error):
                download.assert_not_called()
            else:
                download.assert_called_once()
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        ("image/jpeg", b"\xff\xd8\xff"),
        ("image/gif", b"GIF89a"),
        ("image/webp", b"RIFF\x00\x00\x00\x00WEBP"),
        ("image/avif", b"\x00\x00\x00\x18ftypavif"),
        ("video/webm", b"\x1a\x45\xdf\xa3"),
        ("video/ogg", b"OggS"),
        ("audio/ogg", b"OggS"),
        ("audio/mp4", b"\x00\x00\x00\x18ftypM4A "),
        ("audio/wav", b"RIFF\x00\x00\x00\x00WAVE"),
    ],
)
def test_supported_format_signatures(media_type: str, content: bytes) -> None:
    assert media_type in PREVIEW_TYPES
    assert _media_signature(media_type, content)
    assert not _media_signature(media_type, b"<html>wrong format</html>")
