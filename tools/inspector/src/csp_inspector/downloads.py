"""Name the launch option that trusts a blocked file download."""

import os
from collections.abc import Callable
from urllib.parse import unquote_to_bytes, urlsplit

from csp_sdk.backend import FileLink
from csp_sdk.client.downloads import FileDownloader, download_origin
from csp_sdk.errors import InvalidParameterError, OperationError, PermissionDeniedError

# RpcAssetRetrieval raises this when a backend sends a URL that was not requested.
UNCONFIGURED = "file download callback required for URL responses"


def guidance(link: FileLink) -> str:
    """Name the option for a link, keeping an HTTPS link to its origin so no capability leaks."""
    address = urlsplit(link.url)
    if address.scheme == "file":
        path = os.fsdecode(unquote_to_bytes(address.path))
        return f"Restart Inspector with `--download-root` set to a directory that contains {path}."
    origin = download_origin(f"https://{address.netloc}")
    return f"Restart Inspector with `--download-origin {origin}` to load this file."


class InspectorDownload:
    """Wrap the configured downloader so a trust refusal names the option that fixes it."""

    def __init__(self, downloader: FileDownloader | None) -> None:
        self._downloader = downloader

    @property
    def configured(self) -> bool:
        return self._downloader is not None

    @property
    def callback(self) -> Callable[[FileLink], bytes] | None:
        """Keep SDK requests inline-only when no downloader is configured."""
        return self if self.configured else None

    def __call__(self, link: FileLink) -> bytes:
        if self._downloader is None:
            raise PermissionDeniedError(guidance(link))
        try:
            return self._downloader(link)
        except PermissionDeniedError:
            raise PermissionDeniedError(guidance(link)) from None

    def explain(self, error: OperationError) -> OperationError:
        """Replace the SDK's unconfigured-download refusal with launch guidance."""
        if not self.configured and isinstance(error, InvalidParameterError) and str(error) == UNCONFIGURED:
            return PermissionDeniedError(
                "Restart Inspector with `--download-origin` or `--download-root` to load this file."
            )
        return error
