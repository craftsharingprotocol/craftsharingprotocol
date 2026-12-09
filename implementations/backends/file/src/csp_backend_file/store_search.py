"""Bounded recursive search beneath trusted local directories."""

import errno
import os
from collections.abc import Iterator
from itertools import islice
from pathlib import Path

from csp_sdk.backend import StoreSearchHit, StoreSearchRequest
from csp_sdk.backend.contracts import MAX_STORE_SEARCH_LIMIT
from csp_sdk.errors import ErrorReason, InvalidParameterError, OperationError, UnavailableError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import STORE_DIR, STORE_METADATA_FILENAME
from csp_sdk.toolbox.literal_search import store_match

from csp_backend_file.filesystem import FileStores, directory

MAX_DEPTH = 128
MAX_STORE_SEARCH_ENTRIES = 10000
IGNORED_DIRECTORIES = frozenset({".git", ".hg", ".svn", ".venv", "node_modules", "__pycache__"})


def _skip_inaccessible(error: OSError) -> None:
    if error.errno not in {errno.EACCES, errno.EPERM, errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
        raise UnavailableError("filesystem traversal failed during store search") from error


def _walk(fd: int, root: Path, visited: list[int], depth: int = 0) -> Iterator[StoreUri]:
    if depth > MAX_DEPTH:
        raise UnavailableError("store search directory depth limit exceeded")
    with os.scandir(fd) as entries:
        for entry in entries:
            visited[0] += 1
            if visited[0] > MAX_STORE_SEARCH_ENTRIES:
                raise UnavailableError("store search entry limit exceeded; use a narrower root")
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.name in IGNORED_DIRECTORIES:
                continue
            if entry.name == STORE_DIR:
                yield StoreUri("csp+" + root.as_uri())
            else:
                try:
                    with directory(fd, entry.name) as child:
                        yield from _walk(child, root / entry.name, visited, depth + 1)
                except InvalidDataError:
                    continue
                except OSError as exc:
                    _skip_inaccessible(exc)


class FileStoreSearch:
    """Find accessible .csp_store directories without following filesystem links."""

    def __init__(self, stores: FileStores) -> None:
        self.stores = stores

    def _candidates(self) -> set[StoreUri]:
        candidates = set()
        for root in self.stores.addressing.roots:
            visited = [0]
            try:
                with directory(None, str(root).lstrip("/")) as fd:
                    candidates.update(_walk(fd, root, visited))
            except OSError as exc:
                _skip_inaccessible(exc)
        return candidates

    def _available(self, prefix: str) -> Iterator[StoreUri]:
        for store in sorted(self._candidates()):
            if not str(store).startswith(prefix):
                continue
            try:
                with self.stores.open(store):
                    pass
            except OperationError as exc:
                if exc.code not in {"PermissionDenied", "InvalidStoredData", "NotFound"}:
                    raise
                continue
            yield store

    def store_uris(self) -> tuple[StoreUri, ...]:
        """Return the default search scope without silently dropping accessible stores."""
        stores = tuple(islice(self._available("csp+file://"), MAX_STORE_SEARCH_LIMIT + 1))
        if len(stores) > MAX_STORE_SEARCH_LIMIT:
            raise UnavailableError("too many stores for default search; use explicit store scope")
        return stores

    def search_stores(self, request: StoreSearchRequest) -> tuple[StoreSearchHit, ...]:
        """Browse candidates or match all query terms against their metadata text."""
        prefix = request.store_uri_prefix or "csp+file://"
        if prefix != "csp+file://" and not prefix.startswith("csp+file:///"):
            raise InvalidParameterError(
                "store search requires a local file URI prefix",
                reason=ErrorReason.INVALID_STORE_URI,
                parameter="/store_uri_prefix",
            )
        candidates = self._available(prefix)
        if request.query is None:
            return tuple(StoreSearchHit(store) for store in islice(candidates, request.limit))
        terms = tuple(term.casefold() for term in request.query.text.split())
        stores = []
        for store in candidates:
            try:
                with self.stores.open(store) as files:
                    text = files.read(STORE_METADATA_FILENAME).content.decode("utf-8")
            except (OperationError, InvalidDataError, UnicodeError) as exc:
                if isinstance(exc, OperationError) and exc.code not in {
                    "NotFound",
                    "PermissionDenied",
                    "InvalidStoredData",
                }:
                    raise
                raise UnavailableError("store metadata could not be searched") from exc
            folded = text.casefold()
            if all(term in folded for term in terms):
                stores.append(StoreSearchHit(store, store_match(text, terms)))
                if len(stores) == request.limit:
                    break
        return tuple(stores)
