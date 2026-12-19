"""DraftStoreFileSystemProvider: locates the local draft store named by config.yml's draft_store.store_uri."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from csp_sdk.model.catalog import SearchEntry
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri

from csp.workspace.providers._io import resolve_dir

if TYPE_CHECKING:
    from csp.workspace.providers.config_fs import CspConfigFileSystemProvider

DRAFT_STORE_URI_KEY = "draft_store.store_uri"
DEFAULT_DRAFT_STORE = "store"


class DraftStoreFileSystemProvider:
    """Resolves the draft store's canonical ``csp+file://`` StoreUri, defaulting to ``<directory>/store``."""

    def __init__(self, directory: Path, config: CspConfigFileSystemProvider) -> None:
        self._directory = resolve_dir(directory)
        self._config = config

    def uri(self) -> StoreUri:
        """Return the effective draft store URI.

        Raises ``ValueError`` naming the key and config file when the configured value is not a
        canonical local ``csp+file://`` URI.
        """
        configured = self._config.load().draft_store.store_uri
        if configured is None:
            return self.default_uri()
        problem = uri_problem(configured)
        if problem:
            raise ValueError(f"{DRAFT_STORE_URI_KEY} in {self._config.path}: {problem}")
        return StoreUri(configured)

    def default_uri(self) -> StoreUri:
        """Return the URI used when ``draft_store.store_uri`` is unset."""
        return StoreUri.from_path(self._directory / DEFAULT_DRAFT_STORE)

    def path(self) -> Path:
        """Return the draft store's directory."""
        return Path(unquote(urlsplit(str(self.uri())).path))

    def catalog(self) -> tuple[SearchEntry, ...]:
        """Return SDK catalog summaries from the private draft store without network access."""
        from csp.workspace.providers.validation_store_fs import store_catalog

        if not (self.path() / ".csp_store").exists():
            return ()
        return store_catalog(self.uri(), self.path())

    def validate(self) -> None:
        """Validate the local draft store metadata without starting its backend."""
        from csp_sdk.toolbox.file_store import FileStoreReader

        from csp.workspace.providers.validation_store_fs import ValidationStoreFiles

        files = ValidationStoreFiles(self.path(), metadata_only=True)
        FileStoreReader(self.uri(), files.entries, files.read).store_metadata()
        if not files.unchanged():
            raise OSError("draft store changed during validation; retry against a stable store")

    def prepare(self) -> None:
        """Create the draft server's root, the store's parent, when it is missing.

        Raises ``ValueError`` naming the root when it cannot be created.
        """
        root = self.path().parent
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"draft store root {root} cannot be created: {exc}") from exc


def uri_problem(value: str) -> str | None:
    """Describe why *value* is not a canonical local file StoreUri, or return None."""
    parts = urlsplit(value)
    if parts.scheme != "csp+file":
        return f"{value!r} must use the csp+file scheme"
    if parts.netloc:
        return f"{value!r} must not name a host"
    if not parts.path.startswith("/"):
        return f"{value!r} must be an absolute local path"
    try:
        StoreUri(value)
    except CspError as exc:
        return f"{value!r} is not a valid store URI: {exc}"
    try:
        canonical = "csp+" + Path(unquote(parts.path)).resolve().as_uri()
    except (OSError, ValueError) as exc:
        return f"{value!r} is not a usable local path: {exc}"
    if value != canonical:
        return f"{value!r} is not canonical; use {canonical!r}"
    return None
