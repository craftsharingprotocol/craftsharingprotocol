"""Bounded caches for immutable bytes and verified projections, independent of storage."""

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from threading import RLock
from typing import Generic, Protocol, TypeVar

from csp_sdk.model.errors import CspError

DEFAULT_CACHE_BYTES = 16 * 1024 * 1024
DEFAULT_CACHE_ENTRIES = 1024
T = TypeVar("T")


class CacheMissError(Exception):
    """A speculative read requires an authoritative read or missing input."""


def _bounds(max_bytes: int, max_entries: int) -> tuple[int, int]:
    if type(max_bytes) is not int or type(max_entries) is not int or min(max_bytes, max_entries) < 0:
        raise ValueError("cache bounds must be nonnegative integers")
    return max_bytes, max_entries


class ProjectionCache(Generic[T]):
    """Bound immutable objects and share successful builds across callers."""

    def __init__(
        self,
        storage: "ByteCache | None" = None,
        *,
        max_bytes: int = DEFAULT_CACHE_BYTES,
        max_entries: int = DEFAULT_CACHE_ENTRIES,
    ) -> None:
        self.max_bytes, self.max_entries = _bounds(max_bytes, max_entries)
        self.storage = storage
        self._entries: OrderedDict[str, tuple[T, int]] = OrderedDict()
        self._bytes = 0
        self._lock = RLock()
        self._pending: dict[str, Future[T]] = {}

    def resolve(self, key: str, build: Callable[[], bytes], decode: Callable[[bytes], T]) -> T:
        """Share one successful build; malformed projections are rebuilt from sources."""

        def load() -> tuple[T, int]:
            raw, result = self._load(key, build, decode)
            return result, len(raw)

        return self.memoize(key, load)

    def peek(self, key: str) -> T | None:
        """Return a retained object without building it."""
        with self._lock:
            if key not in self._entries:
                return None
            self._entries.move_to_end(key)
            return self._entries[key][0]

    def memoize(self, key: str, load: Callable[[], tuple[T, int]]) -> T:
        """Share bounded immutable objects without requiring another serialized representation."""
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key][0]
            pending = self._pending.get(key)
            owner = pending is None
            if pending is None:
                pending = Future()
                self._pending[key] = pending
        if not owner:
            return pending.result()
        try:
            result, size = load()
            if type(size) is not int or size < 0:
                raise ValueError("projection size must be a nonnegative integer")
            with self._lock:
                if size <= self.max_bytes:
                    self._entries[key] = result, size
                    self._bytes += size
                    while self._bytes > self.max_bytes or len(self._entries) > self.max_entries:
                        _, (_, size) = self._entries.popitem(last=False)
                        self._bytes -= size
            pending.set_result(result)
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._pending[key]
        return result

    def _load(self, key: str, build: Callable[[], bytes], decode: Callable[[bytes], T]) -> tuple[bytes, T]:
        raw = self.storage.get(key) if self.storage is not None else None
        if raw is not None:
            try:
                return raw, decode(raw)
            except (CspError, ValueError):
                pass
        raw = build()
        result = decode(raw)
        if self.storage is not None:
            self.storage.put(key, raw)
        return raw, result


class ByteCache(Protocol):
    """Bounded storage for immutable, caller-keyed bytes."""

    def get(self, key: str) -> bytes | None:
        """Read an object when present."""
        ...

    def put(self, key: str, data: bytes) -> None:
        """Store an object within the cache budget."""
        ...

    def delete(self, key: str) -> None:
        """Discard an object from every storage tier."""
        ...


class HotCache:
    """Promote disk objects into a bounded process-local LRU."""

    def __init__(
        self, cold: ByteCache, *, max_bytes: int = DEFAULT_CACHE_BYTES, max_entries: int = DEFAULT_CACHE_ENTRIES
    ) -> None:
        self.max_bytes, self.max_entries = _bounds(max_bytes, max_entries)
        self.cold = cold
        self._entries: OrderedDict[str, bytes] = OrderedDict()
        self._bytes = 0
        self._lock = RLock()

    def get(self, key: str) -> bytes | None:
        """Serve hot bytes or promote one checked cold read."""
        with self._lock:
            data = self._entries.get(key)
            if data is not None:
                self._entries.move_to_end(key)
                return data
            data = self.cold.get(key)
            if data is not None:
                self._remember(key, data)
            return data

    def put(self, key: str, data: bytes) -> None:
        """Publish bytes to disk before making them available in memory."""
        with self._lock:
            self.cold.put(key, data)
            self._remember(key, data)

    def delete(self, key: str) -> None:
        """Forget a snapshot hint in memory and persistent storage."""
        with self._lock:
            self.cold.delete(key)
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._bytes -= len(previous)

    def _remember(self, key: str, data: bytes) -> None:
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._bytes -= len(previous)
        if len(data) > self.max_bytes:
            return
        self._entries[key] = data
        self._bytes += len(data)
        while self._bytes > self.max_bytes or len(self._entries) > self.max_entries:
            _, evicted = self._entries.popitem(last=False)
            self._bytes -= len(evicted)
