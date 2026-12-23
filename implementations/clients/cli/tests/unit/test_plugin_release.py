"""Tests for csp.workflow.plugin_release.check_latest_release.

`published_release_tags` (the ``gh`` subprocess call) is monkeypatched at the
module level rather than exercised for real, the same way other gh.py wrappers
(e.g. ``get_username``) are stubbed in this codebase's tests -- see
test_health.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.workflow.plugin_release import RELEASE_CHECK_TIMEOUT_SECONDS, check_latest_release
from csp.workspace import Workspace


def _plugin_root(tmp_path: Path, *, channel_dir: str, version: str, repository: str | None) -> Path:
    root = tmp_path / "marketplace" / channel_dir / version
    (root / ".claude-plugin").mkdir(parents=True)
    payload = {"version": version}
    if repository is not None:
        payload["repository"] = repository
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(payload))
    return root


def _ws(tmp_path: Path) -> Workspace:
    return Workspace(root=tmp_path / ".csp")


def test_behind_latest_release(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["v0.6.0"]
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is True
    assert status.installed_version == "0.5.0"
    assert status.latest_version == "0.6.0"
    assert status.update_available is True
    assert status.repo == "github.com/craftsharingprotocol/craftsharingprotocol"


def test_selects_latest_plugin_release_by_version(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tags = ["spec-v3.0.0", "csp-future--v4.0.0", "csp--v0.9.0", "v0.8.0", "csp--v0.10.0"]
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: tags
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.9.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(_fresh_cache("spec-v3.0.0"))

    status = check_latest_release(ws, plugin_root=root)

    assert status.checked is True
    assert status.latest_version == "0.10.0"
    assert status.update_available is True
    cached = ws.latest_release_cache().load()
    assert cached is not None
    assert cached.tag_name == "csp--v0.10.0"


def test_reports_when_only_specification_releases_exist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["spec-v1.0.0"]
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "no plugin release"


def test_already_latest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["v0.6.0"]
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.6.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is True
    assert status.update_available is False


def test_ahead_of_latest_release(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["v0.6.0"]
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="9.9.9",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is True
    assert status.update_available is False


def test_targets_enterprise_host_from_repository_field(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def _fake(slug: str, *, host: str | None = None, timeout: float | None = None) -> list[str]:
        seen["slug"] = slug
        seen["host"] = host
        seen["timeout"] = timeout
        return ["v0.6.0"]

    monkeypatch.setattr("csp.workflow.plugin_release.published_release_tags", _fake)
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository="https://ghe.example.com/dev/csp")

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert seen == {"slug": "dev/csp", "host": "ghe.example.com", "timeout": RELEASE_CHECK_TIMEOUT_SECONDS}
    assert status.repo == "ghe.example.com/dev/csp"


def test_skips_on_canary_channel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags",
        lambda slug, *, host=None, timeout=None: pytest.fail("must not call gh on a non-release channel"),
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp-canary",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "channel"
    assert status.channel == "canary"
    assert status.installed_version == "0.5.0"


def test_skips_on_dev_channel(tmp_path: Path) -> None:
    root = _plugin_root(
        tmp_path,
        channel_dir="csp-dev",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.channel == "dev"
    assert status.installed_version == "0.5.0"


def test_unreadable_plugin_json_on_dev_channel_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "marketplace" / "csp-dev" / "0.5.0"
    root.mkdir(parents=True)

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "plugin.json unreadable"
    assert status.channel == "dev"


def test_reason_when_repository_field_missing(tmp_path: Path) -> None:
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=None)

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "repository unresolvable"
    assert status.installed_version == "0.5.0"


def test_reason_when_plugin_json_missing(tmp_path: Path) -> None:
    # A release-channel-shaped path, but plugin.json was never written.
    root = tmp_path / "marketplace" / "csp" / "0.5.0"
    root.mkdir(parents=True)

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "plugin.json unreadable"


def test_network_failure_is_not_checked_but_reports_installed_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: None
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is False
    assert status.reason == "network"
    assert status.installed_version == "0.5.0"


def test_uses_cache_within_ttl_and_skips_gh_call(tmp_path: Path) -> None:
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(_fresh_cache("v0.7.0"))

    status = check_latest_release(ws, plugin_root=root)

    assert status.checked is True
    assert status.latest_version == "0.7.0"


def test_refresh_bypasses_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "csp.workflow.plugin_release.published_release_tags", lambda slug, *, host=None, timeout=None: ["v0.8.0"]
    )
    root = _plugin_root(
        tmp_path,
        channel_dir="csp",
        version="0.5.0",
        repository="https://github.com/craftsharingprotocol/craftsharingprotocol",
    )
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(_fresh_cache("v0.7.0"))

    status = check_latest_release(ws, plugin_root=root, refresh=True)

    assert status.latest_version == "0.8.0"


_REPO = "https://github.com/craftsharingprotocol/craftsharingprotocol"
_SIX_HOURS = 6 * 60 * 60


def _counting_lookup(monkeypatch: pytest.MonkeyPatch, result: list[str] | None) -> list[str]:
    calls: list[str] = []

    def _fake(slug: str, *, host: str | None = None, timeout: float | None = None) -> list[str] | None:
        calls.append(slug)
        return result

    monkeypatch.setattr("csp.workflow.plugin_release.published_release_tags", _fake)
    return calls


@pytest.mark.parametrize(
    ("tags", "reason"),
    [(None, "network"), (["spec-v1.0.0"], "no plugin release")],
    ids=["network", "no-plugin-release"],
)
def test_failed_lookup_is_cached_and_not_retried_within_ttl(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tags: list[str] | None, reason: str
) -> None:
    calls = _counting_lookup(monkeypatch, tags)
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)

    first = check_latest_release(ws, plugin_root=root)
    second = check_latest_release(ws, plugin_root=root)

    assert len(calls) == 1
    assert second == first
    assert second.checked is False
    assert second.reason == reason
    assert second.installed_version == "0.5.0"
    assert second.repo == "github.com/craftsharingprotocol/craftsharingprotocol"


def test_cached_failure_is_not_retried_within_six_hours(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from csp.workspace.cache import LatestReleaseCache

    calls = _counting_lookup(monkeypatch, ["v0.6.0"])
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(LatestReleaseCache(ts=_now() - _SIX_HOURS + 60, reason="no plugin release"))

    status = check_latest_release(ws, plugin_root=root)

    assert calls == []
    assert status.checked is False
    assert status.reason == "no plugin release"


def test_cached_failure_is_retried_after_six_hours(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from csp.workspace.cache import LatestReleaseCache

    calls = _counting_lookup(monkeypatch, ["v0.6.0"])
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(LatestReleaseCache(ts=_now() - _SIX_HOURS - 1, reason="network"))

    status = check_latest_release(ws, plugin_root=root)

    assert len(calls) == 1
    assert status.checked is True
    assert status.latest_version == "0.6.0"
    cached = ws.latest_release_cache().load()
    assert cached is not None
    assert cached.tag_name == "v0.6.0"


def test_successful_lookup_is_reused_past_six_hours(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from csp.workspace.cache import LatestReleaseCache

    calls = _counting_lookup(monkeypatch, ["v0.8.0"])
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(LatestReleaseCache(ts=_now() - _SIX_HOURS - 60, tag_name="v0.7.0"))

    status = check_latest_release(ws, plugin_root=root)

    assert calls == []
    assert status.latest_version == "0.7.0"


def test_refresh_bypasses_cached_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from csp.workspace.cache import LatestReleaseCache

    calls = _counting_lookup(monkeypatch, ["v0.6.0"])
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)
    ws.latest_release_cache().save(LatestReleaseCache(ts=_now(), reason="network"))

    status = check_latest_release(ws, plugin_root=root, refresh=True)

    assert len(calls) == 1
    assert status.checked is True
    assert status.latest_version == "0.6.0"


def test_old_format_cache_file_loads_as_successful_lookup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = _counting_lookup(monkeypatch, None)
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)
    ws = _ws(tmp_path)
    cache_file = ws.cache / "latest_release.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"ts": _now(), "tag_name": "v0.7.0"}))

    status = check_latest_release(ws, plugin_root=root)

    assert calls == []
    assert status.checked is True
    assert status.latest_version == "0.7.0"


@pytest.mark.parametrize("tags", [None, ["v0.6.0"]], ids=["failed", "succeeded"])
def test_unwritable_cache_does_not_fail_the_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tags: list[str] | None
) -> None:
    from csp.workspace.providers.cache_fs import TimedCacheFileSystemProvider

    def _raise(self: object, payload: object) -> None:
        raise OSError("read-only file system")

    _counting_lookup(monkeypatch, tags)
    monkeypatch.setattr(TimedCacheFileSystemProvider, "save", _raise)
    root = _plugin_root(tmp_path, channel_dir="csp", version="0.5.0", repository=_REPO)

    status = check_latest_release(_ws(tmp_path), plugin_root=root)

    assert status.checked is (tags is not None)
    assert status.reason == ("" if tags is not None else "network")


def _fresh_cache(tag_name: str):
    from csp.workspace.cache import LatestReleaseCache

    return LatestReleaseCache(ts=_now(), tag_name=tag_name)


def _now() -> float:
    import time

    return time.time()
