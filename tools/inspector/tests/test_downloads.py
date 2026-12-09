"""Verify that blocked downloads name the launch option without leaking capabilities."""

from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
from csp_sdk.backend import FileLink
from csp_sdk.client.downloads import FileDownloader
from csp_sdk.errors import InvalidParameterError, OperationError, PermissionDeniedError, UnavailableError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri

from csp_inspector.downloads import UNCONFIGURED, InspectorDownload

ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
URI = CraftUri(StoreUri("csp+https://github.com/acme/crafts"), ID, "sha256:" + "a" * 64)
ORIGIN_GUIDANCE = "Restart Inspector with `--download-origin https://storage.example:8443` to load this file."


def link(url: str, uri: CraftUri = URI) -> FileLink:
    return FileLink("assets/data.bin", url, uri, 4)


def opener(content: bytes | None) -> Mock:
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = content
    result = Mock()
    if content is None:
        result.open.side_effect = OSError("connection reset")
    else:
        result.open.return_value = response
    return result


@pytest.mark.parametrize(
    "downloader",
    [None, FileDownloader(("https://other.example",), opener(b"data"))],
    ids=["unconfigured", "untrusted"],
)
def test_https_refusal_names_only_the_origin(downloader: FileDownloader | None) -> None:
    with pytest.raises(PermissionDeniedError) as caught:
        InspectorDownload(downloader)(link("https://Storage.Example:8443/bucket/object?signature=secret"))
    assert str(caught.value) == ORIGIN_GUIDANCE
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("configured", [False, True])
def test_file_refusal_names_the_download_root_option(tmp_path: Path, configured: bool) -> None:
    other = tmp_path / "other"
    other.mkdir()
    store = tmp_path.resolve() / "store"
    target = store / "data.bin"
    downloader = FileDownloader((), roots=(other,)) if configured else None
    uri = CraftUri(StoreUri("csp+" + store.as_uri()), ID, URI.digest)
    with pytest.raises(PermissionDeniedError) as caught:
        InspectorDownload(downloader)(link(target.as_uri(), uri))
    assert str(caught.value) == f"Restart Inspector with `--download-root` set to a directory that contains {target}."


@pytest.mark.parametrize(
    ("content", "error", "message"),
    [
        (b"short", InvalidDataError, "download byte size differs"),
        (None, UnavailableError, "file download failed"),
    ],
    ids=["size-mismatch", "network-failure"],
)
def test_other_download_failures_pass_through(content: bytes | None, error: type[Exception], message: str) -> None:
    download = InspectorDownload(FileDownloader(("https://storage.example",), opener(content)))
    with pytest.raises(error, match=message):
        download(link("https://storage.example/object?signature=secret"))


def test_unconfigured_download_keeps_sdk_requests_inline_only() -> None:
    assert InspectorDownload(None).callback is None
    configured = InspectorDownload(FileDownloader(("https://storage.example",), opener(b"data")))
    assert configured.configured
    assert configured.callback is configured


@pytest.mark.parametrize(
    ("configured", "error", "explained"),
    [
        (False, InvalidParameterError(UNCONFIGURED), True),
        (False, InvalidParameterError("file retrieval requires a pinned revision"), False),
        (True, InvalidParameterError(UNCONFIGURED), False),
        (False, UnavailableError("file download failed"), False),
    ],
)
def test_explain_replaces_only_the_unconfigured_refusal(
    configured: bool, error: OperationError, explained: bool
) -> None:
    download = InspectorDownload(FileDownloader(("https://storage.example",), opener(b"data")) if configured else None)
    result = download.explain(error)
    if explained:
        assert isinstance(result, PermissionDeniedError)
        assert str(result) == "Restart Inspector with `--download-origin` or `--download-root` to load this file."
    else:
        assert result is error
