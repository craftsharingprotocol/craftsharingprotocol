"""Portable cache behavior exercised with an independent in-memory byte store."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from csp_sdk.errors import OperationError, UnavailableError
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.toolbox.cache import HotCache, ProjectionCache


class MemoryBytes:
    """Provide the byte-storage contract without a filesystem or backend."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        """Read one retained byte sequence."""
        return self.data.get(key)

    def put(self, key: str, data: bytes) -> None:
        """Retain one byte sequence."""
        self.data[key] = data

    def delete(self, key: str) -> None:
        """Discard one byte sequence."""
        self.data.pop(key, None)


def test_hot_reads_skip_disk_and_restarts_promote_checked_bytes() -> None:
    """One cold read fills each process-local cache, including empty objects."""
    cold = MemoryBytes()
    cold.put("object", b"")
    counted = Mock(wraps=cold)
    hot = HotCache(counted)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(hot.get, ["object"] * 8)) == [b""] * 8
    assert counted.get.call_count == 1
    assert HotCache(cold).get("object") == b""


@pytest.mark.parametrize("budget", ["max_bytes", "max_entries"])
def test_hot_eviction_keeps_cold_objects(budget: str) -> None:
    """Eviction respects recency and leaves restartable disk data intact."""
    cold = MemoryBytes()
    counted = Mock(wraps=cold)
    hot = HotCache(counted, **{budget: 2})
    hot.put("first", b"a")
    hot.put("second", b"b")
    assert hot.get("first") == b"a"
    hot.put("third", b"c")
    assert hot.get("first") == b"a"
    counted.get.assert_not_called()
    assert hot.get("second") == b"b"
    counted.get.assert_called_once_with("second")


def test_failed_disk_write_is_not_published_in_memory() -> None:
    """A failed write cannot leave a hot-only acknowledgement."""
    cold = MemoryBytes()
    failed = Mock(wraps=cold)
    failed.put.side_effect = UnavailableError("disk failed")
    hot = HotCache(failed)
    with pytest.raises(OperationError):
        hot.put("object", b"bytes")
    assert hot.get("object") is None


def test_deleted_snapshot_cannot_return_from_either_cache_tier() -> None:
    """Invalidated hints stay absent across repeated calls and backend restarts."""
    cold = MemoryBytes()
    hot = HotCache(cold)
    hot.put("snapshot", b"previous")
    assert hot.get("snapshot") == b"previous"
    hot.delete("snapshot")
    assert hot.get("snapshot") is None
    assert HotCache(cold).get("snapshot") is None


def test_projection_builds_are_shared_and_failures_are_retryable() -> None:
    """Only a successful, validated complete projection becomes cached."""
    cold = MemoryBytes()
    cache = ProjectionCache[dict](cold)
    build = Mock(return_value=b'{"ready":true}')
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: cache.resolve("projection", build, json.loads), range(8)))
    assert all(result == {"ready": True} for result in results)
    assert build.call_count == 1
    broken = Mock(side_effect=InvalidDataError("catalog", "invalid source"))
    with pytest.raises(InvalidDataError):
        cache.resolve("other", broken, json.loads)
    assert cold.get("other") is None
    assert cache.resolve("other", build, json.loads) == {"ready": True}


def test_malformed_backend_projection_is_rebuilt() -> None:
    """A backend's ordinary decoder error rejects a retained projection."""
    cold = MemoryBytes()
    cold.put("projection", b"invalid json")
    cache = ProjectionCache[dict](cold)
    build = Mock(return_value=b'{"ready":true}')
    assert cache.resolve("projection", build, json.loads) == {"ready": True}
    build.assert_called_once()
    assert cold.get("projection") == b'{"ready":true}'


@pytest.mark.parametrize("code", ["PermissionDenied", "Unavailable"])
def test_decoder_access_failures_are_not_retried(code: str) -> None:
    """Only invalid projections permit a rebuild; authority failures remain visible."""
    cold = MemoryBytes()
    cold.put("projection", b"retained")
    cache = ProjectionCache[dict](cold)
    build = Mock(return_value=b'{"ready":true}')
    decode = Mock(side_effect=OperationError.from_code(code, "source check failed"))
    with pytest.raises(OperationError):
        cache.resolve("projection", build, decode)
    build.assert_not_called()


def test_cold_projection_build_does_not_block_another_hot_key() -> None:
    """A refresh can build a new snapshot while readers reuse the previous projection."""
    cache = ProjectionCache[dict](MemoryBytes())
    assert cache.resolve("hot", lambda: b'{"ready":true}', json.loads) == {"ready": True}
    entered, release = Event(), Event()

    def blocked() -> bytes:
        entered.set()
        assert release.wait(10)
        return b'{"new":true}'

    with ThreadPoolExecutor(max_workers=2) as pool:
        fresh = pool.submit(cache.resolve, "new", blocked, json.loads)
        try:
            assert entered.wait(5)
            hot = pool.submit(cache.resolve, "hot", lambda: pytest.fail("hot key rebuilt"), json.loads)
            assert hot.result(timeout=2) == {"ready": True}
        finally:
            release.set()
        assert fresh.result(timeout=5) == {"new": True}


@pytest.mark.parametrize("bounds", [{"max_bytes": -1}, {"max_entries": -1}, {"max_entries": True}])
def test_invalid_cache_bounds_fail(bounds: dict[str, int]) -> None:
    """Invalid retention settings cannot produce an unbounded cache."""
    with pytest.raises(ValueError, match="nonnegative integers"):
        HotCache(MemoryBytes(), **bounds)
    with pytest.raises(ValueError, match="nonnegative integers"):
        ProjectionCache(**bounds)


@pytest.mark.parametrize("bounds", [{"max_bytes": 3}, {"max_entries": 1}])
def test_projection_eviction_and_oversized_results(bounds: dict[str, int]) -> None:
    """Typed values share byte and entry limits without requiring serialization."""
    cache = ProjectionCache[bytes](**bounds)
    cache.memoize("first", lambda: (b"abc", 3))
    cache.memoize("second", lambda: (b"def", 3))
    rebuilt = Mock(return_value=(b"new", 3))
    assert cache.memoize("first", rebuilt) == b"new"
    rebuilt.assert_called_once()
    oversized = ProjectionCache[bytes](max_bytes=1)
    build = Mock(return_value=(b"large", 5))
    calls = 2
    for _ in range(calls):
        assert oversized.memoize("value", build) == b"large"
    assert build.call_count == calls


@pytest.mark.parametrize("size", [-1, True, 1.5])
def test_invalid_projection_weight_is_not_retained(size: int) -> None:
    """A backend cannot bypass eviction with an invalid payload weight."""
    cache = ProjectionCache[bytes]()
    with pytest.raises(ValueError, match="nonnegative integer"):
        cache.memoize("value", lambda: (b"bad", size))
    assert cache.memoize("value", lambda: (b"good", 4)) == b"good"
