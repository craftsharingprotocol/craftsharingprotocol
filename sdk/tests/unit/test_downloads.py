"""Application downloads use explicit origins, bounded reads, and sanitized failures."""

from email.message import Message
from http.client import HTTPResponse, IncompleteRead
from io import BytesIO
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, OpenerDirector, ProxyHandler, Request, build_opener
from urllib.response import addinfourl

import pytest

from csp_sdk.backend import FileLink
from csp_sdk.client.downloads import FileDownloader, RejectRedirects, download_origin
from csp_sdk.errors import OperationError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri

URI = CraftUri.parse("csp+https://github.com/alice/store#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:" + "0" * 64)
LINK = FileLink("content/payload.bin", "https://storage.example/file?secret=capability", URI, 2)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://storage.example", "https://storage.example"),
        ("https://STORAGE.example:443/", "https://storage.example"),
        ("https://storage.example:8443", "https://storage.example:8443"),
        ("https://[::1]:443", "https://[::1]"),
    ],
)
def test_trusted_origins_are_canonical(value: str, expected: str) -> None:
    """Equivalent HTTPS origins have a single allowlist entry."""
    assert download_origin(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "http://storage.example",
        "https://",
        "https://user:pass@storage.example",
        "https://storage.example/file",
        "https://storage.example?",
        "https://storage.example#",
        "https://storage.example:0",
        "https://storage.example:bad",
        "https://storage.example:65536",
        "https://storage.example\\evil",
        "https://storage.example\n",
        "https://storâge.example",
    ],
)
def test_invalid_origin_configuration_is_rejected(value: str) -> None:
    """An origin can only identify an HTTPS host and port."""
    with pytest.raises(ValueError, match=r"origin|[Pp]ort"):
        download_origin(value)


@pytest.mark.parametrize("origins", [(), ("https://other.example",), ("https://storage.example:8443",)])
def test_untrusted_origins_never_reach_transport(origins: tuple[str, ...]) -> None:
    """Reject an untrusted origin without sending a network request."""
    opener = Mock(spec=OpenerDirector)
    with pytest.raises(OperationError) as error:
        FileDownloader(origins, opener)(LINK)
    assert error.value.code == "PermissionDenied"
    assert "capability" not in str(error.value)
    opener.open.assert_not_called()


@pytest.mark.parametrize("content", [b"\x00\xff", b"", b"\x00", b"\x00\xff\x00"])
def test_downloads_bound_reads_and_omit_credentials(content: bytes) -> None:
    """Request exact file bytes using a bounded, credential-free read."""
    opener = Mock(spec=OpenerDirector)
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = content
    opener.open.return_value = response
    download = FileDownloader(("https://storage.example:443",), opener)
    if content == b"\x00\xff":
        assert download(LINK) == content
    else:
        with pytest.raises(InvalidDataError):
            download(LINK)
    request = opener.open.call_args.args[0]
    assert request.full_url == LINK.url
    assert request.data is None
    assert dict(request.header_items()) == {"Accept": "application/octet-stream", "Accept-encoding": "identity"}
    assert opener.open.call_args.kwargs == {"timeout": 30}
    response.read.assert_called_once_with(LINK.size + 1)
    response.__exit__.assert_called_once()


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_redirects_are_rejected_even_to_another_https_origin(code: int) -> None:
    """The downloader never hands a capability to a redirect target."""
    requests = []

    class RedirectReply(addinfourl):
        msg = "redirect"

    class RedirectSource(HTTPSHandler):
        def https_open(self, req: Request) -> HTTPResponse:
            requests.append(req.full_url)
            headers = Message()
            headers["Location"] = "https://other.example/file"
            return cast("HTTPResponse", RedirectReply(BytesIO(), headers, req.full_url, code))

    opener = build_opener(ProxyHandler({}), RejectRedirects(), RedirectSource())
    with pytest.raises(OperationError) as error:
        FileDownloader(("https://storage.example", "https://other.example"), opener)(LINK)
    assert error.value.code == "Unavailable"
    assert requests == [LINK.url]


@pytest.mark.parametrize(
    "failure",
    [
        HTTPError(LINK.url, 302, "redirect", Message(), None),
        URLError(LINK.url),
        TimeoutError(LINK.url),
        IncompleteRead(b"", LINK.size),
    ],
)
def test_transport_failures_hide_capabilities(failure: Exception) -> None:
    """A transport error exposes no download capability in its details."""
    opener = Mock(spec=OpenerDirector)
    opener.open.side_effect = failure
    with pytest.raises(OperationError) as error:
        FileDownloader(("https://storage.example",), opener)(LINK)
    assert error.value.code == "Unavailable"
    assert "capability" not in str(error.value)
    assert error.value.__suppress_context__ is True


@pytest.mark.parametrize("fault", [None, "outside", "symlink", "directory-link", "hardlink", "size"])
def test_local_downloads_enforce_directory_boundaries(tmp_path: Path, fault: str | None) -> None:
    """Local URLs require a trusted directory, bounded regular bytes, and no links."""
    root = tmp_path / "trusted space"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    path = root / "payload.bin"
    path.write_bytes(b"\x00\xff")
    if fault == "outside":
        path = outside / "payload.bin"
        path.write_bytes(b"\x00\xff")
    elif fault in {"symlink", "hardlink"}:
        source = outside / "source.bin"
        source.write_bytes(b"\x00\xff")
        path.unlink()
        if fault == "symlink":
            path.symlink_to(source)
        else:
            path.hardlink_to(source)
    elif fault == "directory-link":
        (outside / "payload.bin").write_bytes(b"\x00\xff")
        (root / "alias").symlink_to(outside, target_is_directory=True)
        path = root / "alias/payload.bin"
    elif fault == "size":
        path.write_bytes(b"longer")
    uri = CraftUri.parse(str(URI).replace("csp+https://github.com/alice/store", ("csp+" + root.as_uri())))
    link = FileLink("assets/payload.bin", path.as_uri(), uri, 2)
    opener = Mock(spec=OpenerDirector)
    download = FileDownloader((), opener, roots=(root,))
    if fault is None:
        assert download(link) == b"\x00\xff"
        with pytest.raises(OperationError, match="configured trusted roots"):
            FileDownloader((), opener)(link)
    else:
        with pytest.raises((OperationError, InvalidDataError)):
            download(link)
    opener.open.assert_not_called()
