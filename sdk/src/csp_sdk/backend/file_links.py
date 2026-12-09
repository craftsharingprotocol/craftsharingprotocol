"""Reusable backend policy for locating verified files through download links."""

from collections.abc import Callable
from dataclasses import dataclass

from csp_sdk.backend.contracts import FileLink
from csp_sdk.backend.operations import FileLinkProvider
from csp_sdk.errors import OperationError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.revision import File

DEFAULT_FILE_LINK_MIN_SIZE = 1


@dataclass(frozen=True)
class FileLinkPolicy:
    """Prefer storage links for assets at or above a backend-configured size in MiB."""

    min_size: int = DEFAULT_FILE_LINK_MIN_SIZE

    def __post_init__(self) -> None:
        if type(self.min_size) is not int or self.min_size < 1:
            raise ValueError("file link minimum size must be a positive integer in MiB")

    @property
    def minimum_bytes(self) -> int:
        """Smallest original file size at which a link is preferred."""
        return self.min_size * 1024 * 1024

    def prefers_inline(self, size: int, *, allow_small: bool) -> bool:
        """Prefer inline delivery below the threshold when the caller can use it."""
        return not allow_small and size < self.minimum_bytes

    def wrap(self, provider: Callable[[CraftUri, File], FileLink | None]) -> FileLinkProvider:
        """Apply the size preference and retain inline bytes when link lookup is unavailable."""

        def file_link(uri: CraftUri, file: File, /, *, allow_small: bool = False) -> FileLink | None:
            if self.prefers_inline(len(file.content), allow_small=allow_small):
                return None
            try:
                return provider(uri, file)
            except OperationError as exc:
                if exc.code == "Unavailable":
                    return None
                raise

        return file_link
