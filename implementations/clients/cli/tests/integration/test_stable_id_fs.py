"""StableIdFileSystemProvider: persistence, repair, and loser-of-the-race behavior for any id shape."""

from __future__ import annotations

import re
from pathlib import Path

from csp.workspace.providers.stable_id_fs import StableIdFileSystemProvider

_PATTERN = re.compile(r"id-[0-9]+")


def _provider(path: Path, ids: list[str]) -> StableIdFileSystemProvider:
    return StableIdFileSystemProvider(path, _PATTERN, lambda: ids.pop(0))


def test_resolve_creates_the_parent_directory_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "stable-id"
    assert _provider(path, ["id-1"]).resolve() == "id-1"
    assert path.read_text(encoding="utf-8") == "id-1"


def test_resolve_returns_the_persisted_id_without_minting(tmp_path: Path) -> None:
    path = tmp_path / "stable-id"
    path.write_text("id-7\n", encoding="utf-8")
    assert _provider(path, []).resolve() == "id-7"


def test_resolve_replaces_a_value_that_does_not_match_the_pattern(tmp_path: Path) -> None:
    path = tmp_path / "stable-id"
    path.write_text("garbage", encoding="utf-8")
    assert _provider(path, ["id-2"]).resolve() == "id-2"
    assert path.read_text(encoding="utf-8") == "id-2"


def test_resolve_returns_the_winner_when_the_file_appears_during_creation(tmp_path: Path) -> None:
    path = tmp_path / "stable-id"

    def lose_the_race() -> str:
        path.write_text("id-9", encoding="utf-8")
        return "id-3"

    provider = StableIdFileSystemProvider(path, _PATTERN, lose_the_race)
    assert provider.resolve() == "id-9"
    assert path.read_text(encoding="utf-8") == "id-9"
