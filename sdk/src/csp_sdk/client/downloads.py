"""Application-owned downloads from explicitly trusted origins and directories."""

import os
import stat
from http.client import HTTPException
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener

from csp_sdk.backend import FileLink
from csp_sdk.errors import PermissionDeniedError, UnavailableError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri


def download_origin(value: str) -> str:
    """Validate an HTTPS origin without path, credentials, query, or fragment."""
    address = urlsplit(value)
    if (
        address.scheme != "https"
        or not address.hostname
        or address.username is not None
        or address.password is not None
        or address.path not in ("", "/")
        or "?" in value
        or "#" in value
        or "\\" in value
        or any(not " " < char < "\x7f" for char in value)
        or address.port == 0
    ):
        raise ValueError("expected an HTTPS origin without credentials, path, query, or fragment")
    host = address.hostname.lower()
    host = f"[{host}]" if ":" in host else host
    port = f":{address.port}" if address.port not in (None, 443) else ""
    return f"https://{host}{port}"


class RejectRedirects(HTTPRedirectHandler):
    """Keep a trusted initial destination from delegating access to another URL."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Disallow a server from redirecting a capability download."""


class FileDownloader:
    """Read bounded file bytes through an injected opener without retaining capabilities."""

    def __init__(
        self, origins: tuple[str, ...], opener: OpenerDirector | None = None, *, roots: tuple[Path, ...] = ()
    ) -> None:
        self._origins = frozenset(download_origin(value) for value in origins)
        self._opener = opener if opener is not None else build_opener(ProxyHandler({}), RejectRedirects())
        self._roots = tuple(root.resolve(strict=True) for root in roots)
        if any(not root.is_dir() for root in self._roots):
            raise ValueError("download roots must be directories")

    def _local(self, link: FileLink) -> bytes:
        path = self._local_path(link.url)
        if not self._within_root(path):
            raise PermissionDeniedError("file download directory is not in the configured trusted roots")
        try:
            fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in path.parts[1:-1]:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                opened = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(opened, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != link.size:
                        raise InvalidDataError(link.path, "expected a regular file with the declared size and one link")
                    return stream.read(link.size + 1)
            finally:
                os.close(fd)
        except OSError:
            raise UnavailableError("local file download failed") from None

    @staticmethod
    def _local_path(url: str) -> Path:
        return Path(os.fsdecode(unquote_to_bytes(urlsplit(url).path)))

    def _within_root(self, path: Path) -> bool:
        return any(path.is_relative_to(root) for root in self._roots)

    def covers_local_store(self, store: StoreUri) -> bool:
        """Check whether local links within a file store can be followed."""
        return store.scheme == "csp+file" and self._within_root(self._local_path(str(store)))

    def __call__(self, link: FileLink) -> bytes:
        """Download a link from a trusted location and check its declared size."""
        address = urlsplit(link.url)
        if address.scheme == "file":
            content = self._local(link)
            if len(content) != link.size:
                raise InvalidDataError(link.path, "download byte size differs from file response")
            return content
        origin = download_origin(f"https://{address.netloc}")
        if origin not in self._origins:
            raise PermissionDeniedError("file download origin is not in the configured trusted origins")
        # FileLink validates the URL scheme before it reaches the downloader.
        request = Request(  # noqa: S310
            link.url, headers={"Accept": "application/octet-stream", "Accept-Encoding": "identity"}
        )
        try:
            with self._opener.open(request, timeout=30) as response:
                content = response.read(link.size + 1)
        except (HTTPException, OSError):
            raise UnavailableError("file download failed") from None
        if len(content) != link.size:
            raise InvalidDataError(link.path, "download byte size differs from file response")
        return content
