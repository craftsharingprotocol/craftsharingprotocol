"""DraftStoreFileSystemProvider: a default under the workspace, or a canonical local file URI."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from csp.workspace import Workspace
from tests.config_helpers import config_file, write_config


def _workspace(root: Path, value: str | None = None) -> Workspace:
    root.mkdir(parents=True, exist_ok=True)
    if value is not None:
        write_config(root, "config.yml", yaml.safe_dump({"draft_store": {"store_uri": value}}), encoding="utf-8")
    return Workspace(root=root)


def test_absent_key_defaults_to_draft_store_under_local_drafts(tmp_path: Path) -> None:
    ws = _workspace(tmp_path / "ws")
    assert str(ws.draft_store_fs_provider().uri()) == (
        "csp+" + (tmp_path / "ws" / "vault" / "data" / "drafts" / "store").resolve().as_uri()
    )


def test_configured_canonical_uri_is_used(tmp_path: Path) -> None:
    value = "csp+" + (tmp_path / "my drafts").resolve().as_uri()
    assert str(_workspace(tmp_path / "ws", value).draft_store_fs_provider().uri()) == value


def test_an_unrelated_config_still_loads_without_validating_the_key(tmp_path: Path) -> None:
    ws = _workspace(tmp_path / "ws", "gh:alice/drafts")
    assert ws.config_fs_provider().load().draft_store.store_uri == "gh:alice/drafts"


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("gh:alice/drafts", "must use the csp+file scheme"),
        ("file:///srv/drafts", "must use the csp+file scheme"),
        ("csp+file:drafts/store", "must be an absolute local path"),
        ("csp+file://host.example/srv/drafts", "must not name a host"),
        ("csp+file:///srv/drafts?x=1", "is not a valid store URI"),
        ("csp+file:///srv/%00drafts", "is not a valid store URI"),
    ],
    ids=["non-file-scheme", "transport-file-scheme", "relative-path", "host", "invalid-uri", "nul-byte"],
)
def test_invalid_values_name_the_key_and_the_file(tmp_path: Path, value: str, reason: str) -> None:
    ws = _workspace(tmp_path / "ws", value)
    with pytest.raises(ValueError, match="draft_store.store_uri") as raised:
        ws.draft_store_fs_provider().uri()
    assert str(config_file(ws.root, "config.yml")) in str(raised.value)
    assert reason in str(raised.value)


def test_non_canonical_value_suggests_the_canonical_form(tmp_path: Path) -> None:
    canonical = "csp+" + (tmp_path / "drafts").resolve().as_uri()
    ws = _workspace(tmp_path / "ws", canonical.replace("/drafts", "/%64rafts"))
    with pytest.raises(ValueError, match="is not canonical") as raised:
        ws.draft_store_fs_provider().uri()
    assert canonical in str(raised.value)
