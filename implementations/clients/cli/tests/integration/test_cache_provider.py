"""Unit tests for CacheFileSystemProvider, TimedCacheFileSystemProvider, and ValidatedCacheFileSystemProvider."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from csp.workspace.cache import IdentityCache, LatestReleaseCache
from csp.workspace.providers.cache_fs import (
    CacheFileSystemProvider,
    TimedCacheFileSystemProvider,
    ValidatedCacheFileSystemProvider,
)

# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_read_missing_returns_none(tmp_path: Path) -> None:
    provider = CacheFileSystemProvider(tmp_path / "absent.json")
    assert provider.read() is None


def test_read_valid_dict(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"key": "v"}))
    provider = CacheFileSystemProvider(path)
    assert provider.read() == {"key": "v"}


def test_read_valid_list(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps([1, 2, 3]))
    provider = CacheFileSystemProvider(path)
    assert provider.read() == [1, 2, 3]


def test_read_unparseable_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("not-json-{")
    provider = CacheFileSystemProvider(path)
    assert provider.read() is None


# ---------------------------------------------------------------------------
# write
# ---------------------------------------------------------------------------


def test_write_creates_parent_dirs(tmp_path: Path) -> None:
    target = tmp_path / "deep" / "nested" / "c.json"
    provider = CacheFileSystemProvider(target)
    provider.write({"a": 1})
    assert target.is_file()
    assert json.loads(target.read_text()) == {"a": 1}


def test_write_overwrites_atomically(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    provider = CacheFileSystemProvider(path)
    provider.write({"v": 1})
    provider.write({"v": 2})
    assert json.loads(path.read_text()) == {"v": 2}


def test_write_leaves_no_tempfile_on_success(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    provider = CacheFileSystemProvider(path)
    provider.write({"v": 1})
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith("tmp")]
    assert leftovers == []


def test_write_round_trips_through_read(tmp_path: Path) -> None:
    provider = CacheFileSystemProvider(tmp_path / "c.json")
    payload = {"key": "abc", "ts": 1700000000.5, "results": [1, 2]}
    provider.write(payload)
    assert provider.read() == payload


# ---------------------------------------------------------------------------
# TimedCacheFileSystemProvider
# ---------------------------------------------------------------------------


def _now() -> float:
    return datetime.now(tz=timezone.utc).timestamp()


def _release_provider(path: Path, ttl: int = 60) -> TimedCacheFileSystemProvider[LatestReleaseCache]:
    return TimedCacheFileSystemProvider(path, LatestReleaseCache, ttl_seconds=ttl)


def test_timed_load_missing_returns_none(tmp_path: Path) -> None:
    provider = _release_provider(tmp_path / "absent.json")
    assert provider.load() is None


def test_timed_load_unparseable_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("not-json-{")
    assert _release_provider(path).load() is None


def test_timed_load_wrong_shape_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"unexpected": "shape"}))
    assert _release_provider(path).load() is None


def test_timed_load_stale_returns_none(tmp_path: Path) -> None:
    provider = _release_provider(tmp_path / "c.json", ttl=60)
    provider.save(LatestReleaseCache(ts=_now() - 61, tag_name="v0.12.2"))
    assert provider.load() is None


def test_timed_load_fresh_at_ttl_boundary(tmp_path: Path) -> None:
    provider = _release_provider(tmp_path / "c.json", ttl=60)
    # Just inside the window — should still load.
    provider.save(LatestReleaseCache(ts=_now() - 59, tag_name="v0.12.2"))
    assert provider.load() is not None


def test_timed_load_old_format_release_cache_is_a_successful_lookup(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"ts": _now(), "tag_name": "v0.12.2"}))
    cached = _release_provider(path).load()
    assert cached is not None
    assert cached.tag_name == "v0.12.2"
    assert cached.reason == ""


def test_timed_failed_release_lookup_round_trips(tmp_path: Path) -> None:
    provider = _release_provider(tmp_path / "c.json")
    provider.save(LatestReleaseCache(ts=_now(), reason="network"))
    cached = provider.load()
    assert cached is not None
    assert cached.tag_name is None
    assert cached.reason == "network"


# ---------------------------------------------------------------------------
# Workspace factory wiring
# ---------------------------------------------------------------------------


def test_csp_root_identity_cache_factory(tmp_csp_home: Path) -> None:
    from csp.workspace import Workspace
    from csp.workspace.cache import IdentityCacheEntry

    root = Workspace(root=tmp_csp_home)
    provider = root.identity_cache()
    provider.save(IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=_now())}))
    loaded = provider.load()
    assert loaded is not None and loaded.hosts["github.com"].user_id == "github.com/alice"


def test_csp_root_identity_cache_keeps_other_hosts_on_save(tmp_csp_home: Path) -> None:
    """Saving a new host's entry must not evict an already-cached host's entry."""
    from csp.workspace import Workspace
    from csp.workspace.cache import IdentityCacheEntry

    root = Workspace(root=tmp_csp_home)
    provider = root.identity_cache()
    provider.save(IdentityCache(hosts={"github.com": IdentityCacheEntry(user_id="github.com/alice", ts=_now())}))

    cached = provider.load()
    assert cached is not None
    hosts = dict(cached.hosts)
    hosts["ghe.example.com"] = IdentityCacheEntry(user_id="ghe.example.com/alice-work", ts=_now())
    provider.save(IdentityCache(hosts=hosts))

    loaded = provider.load()
    assert loaded is not None
    assert loaded.hosts["github.com"].user_id == "github.com/alice"
    assert loaded.hosts["ghe.example.com"].user_id == "ghe.example.com/alice-work"


def test_csp_root_latest_release_cache_factory(tmp_csp_home: Path) -> None:
    from csp.workspace import Workspace

    root = Workspace(root=tmp_csp_home)
    provider = root.latest_release_cache()
    provider.save(LatestReleaseCache(ts=_now(), tag_name="v0.12.2"))
    loaded = provider.load()
    assert loaded is not None and loaded.tag_name == "v0.12.2"


def test_csp_root_latest_release_cache_stale_past_ttl(tmp_csp_home: Path) -> None:
    from csp.workspace import Workspace

    root = Workspace(root=tmp_csp_home)
    provider = root.latest_release_cache()
    provider.save(LatestReleaseCache(ts=_now() - 24 * 60 * 60 - 1, tag_name="v0.12.2"))
    assert provider.load() is None


# ---------------------------------------------------------------------------
# ValidatedCacheFileSystemProvider (caller-supplied freshness policy)
# ---------------------------------------------------------------------------


def _validated_release_provider(path: Path, expected_tag: str) -> ValidatedCacheFileSystemProvider[LatestReleaseCache]:
    return ValidatedCacheFileSystemProvider(
        path,
        LatestReleaseCache,
        is_fresh=lambda c: c.tag_name == expected_tag,
    )


def test_validated_load_missing_returns_none(tmp_path: Path) -> None:
    provider = _validated_release_provider(tmp_path / "absent.json", expected_tag="abc")
    assert provider.load() is None


def test_validated_load_unparseable_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("not-json-{")
    assert _validated_release_provider(path, expected_tag="abc").load() is None


def test_validated_load_wrong_shape_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    # Non-object JSON cannot validate as a cache envelope.
    path.write_text(json.dumps([1, 2, 3]))
    assert _validated_release_provider(path, expected_tag="abc").load() is None


def test_validated_round_trip(tmp_path: Path) -> None:
    provider = _validated_release_provider(tmp_path / "c.json", expected_tag="v1.0.0")
    provider.save(LatestReleaseCache(ts=0, tag_name="v1.0.0"))
    loaded = provider.load()
    assert loaded is not None
    assert loaded.tag_name == "v1.0.0"
    assert loaded.ts == 0


def test_validated_load_stale_returns_none_when_freshness_fails(tmp_path: Path) -> None:
    """Cache fails the is_fresh check (release tag mismatch) -> load() returns None."""
    path = tmp_path / "c.json"
    # Persist a cache stamped with v1.0.0.
    _validated_release_provider(path, expected_tag="v1.0.0").save(LatestReleaseCache(ts=0, tag_name="v1.0.0"))
    # Reload with current expected tag = v2.0.0: freshness check fails.
    assert _validated_release_provider(path, expected_tag="v2.0.0").load() is None


def test_validated_round_trip_preserves_payload_data(tmp_path: Path) -> None:
    provider = _validated_release_provider(tmp_path / "c.json", expected_tag="h1")
    payload = LatestReleaseCache(ts=0, tag_name="h1")
    payload.ts = 123.5
    provider.save(payload)
    loaded = provider.load()
    assert loaded is not None
    assert loaded.ts == 123.5
