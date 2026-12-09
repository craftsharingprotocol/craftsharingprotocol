"""Cache provider primitives: atomic JSON I/O and typed freshness-bounded layers."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from csp.clock import Clock, SystemClock
from csp.workspace.cache import TimedCachePayload
from csp.workspace.providers._io import resolve_dir, write_text_atomic

_log = logging.getLogger(__name__)

TBase = TypeVar("TBase", bound=BaseModel)
TTimed = TypeVar("TTimed", bound=TimedCachePayload)


class CacheFileSystemProvider:
    """File-system access layer for a single JSON cache file.

    Owns atomic-write (``tempfile.mkstemp`` + ``os.rename``) and missing /
    unparseable-file handling. Callers handle TTL, key matching, and schema
    validation on the returned payload.
    """

    def __init__(self, path: Path) -> None:
        self._path = resolve_dir(path)

    def read(self) -> Any:
        """Return parsed JSON from the cache file, or ``None`` if missing or unparseable."""
        if not self._path.exists():
            return None
        try:
            return json.loads(self._path.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def write(self, data: Any) -> None:
        """Atomically write *data* as JSON to the cache file.

        Creates parent directories if absent.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._path, json.dumps(data))


class ValidatedCacheFileSystemProvider(Generic[TBase]):
    """Typed cache layer with caller-supplied freshness policy.

    Composes ``CacheFileSystemProvider`` and adds:
    1. Pydantic validation against ``model_cls`` on load
    2. A freshness check via ``is_fresh(cached) -> bool``

    ``load()`` returns ``None`` when the cache is missing, unparseable,
    fails validation, or fails the freshness check.

    For TTL-bounded freshness see :class:`TimedCacheFileSystemProvider`.
    For other freshness rules, such as content hashes, pass a
    custom ``is_fresh`` callable.
    """

    def __init__(
        self,
        path: Path,
        model_cls: type[TBase],
        is_fresh: Callable[[TBase], bool],
    ) -> None:
        self._cache = CacheFileSystemProvider(path)
        self._model_cls = model_cls
        self._is_fresh = is_fresh

    def load(self) -> TBase | None:
        """Return the cached value if present, parseable, validated, and fresh."""
        data = self._cache.read()
        if not isinstance(data, dict):
            return None
        try:
            cached = self._model_cls.model_validate(data)
        except ValidationError:
            _log.debug("%s.load: invalid cache shape; ignoring", type(self).__name__)
            return None
        if not self._is_fresh(cached):
            return None
        return cached

    def save(self, cache: TBase) -> None:
        """Persist *cache* atomically."""
        self._cache.write(cache.model_dump())


class TimedCacheFileSystemProvider(ValidatedCacheFileSystemProvider[TTimed]):
    """TTL-bounded specialization of :class:`ValidatedCacheFileSystemProvider`.

    Freshness check compares ``cached.ts`` against the current Unix time
    against ``ttl_seconds``. Suitable for caches whose validity is purely
    time-based.
    """

    def __init__(
        self,
        path: Path,
        model_cls: type[TTimed],
        ttl_seconds: int,
        *,
        clock: Clock | None = None,
    ) -> None:
        clock = clock or SystemClock()

        def _is_fresh(cached: TTimed) -> bool:
            age = clock.timestamp() - cached.ts
            return age <= ttl_seconds

        super().__init__(path, model_cls, _is_fresh)
