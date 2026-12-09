"""Workspace identity and store behavior with injected repository dependencies."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from csp.workspace import Workspace
from csp.workspace.providers.config_fs import CspConfigFileSystemProvider
from tests.fakes import FakeProviders, FixedClock


def test_identity_set_and_remove_with_injected_backend(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, clock=FixedClock(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    ws = replace(ws, **FakeProviders(username="alice").dependencies())

    uri, warning = ws.identity.set("github.com/alice")

    assert warning is None
    assert str(uri) == "github.com/alice"
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids == {
        "github.com": "github.com/alice"
    }

    _, warning = ws.identity.set("github.com/alice", remove=True)

    assert warning is None
    assert CspConfigFileSystemProvider(tmp_path / "vault" / "config").load().user_ids == {}


def test_identity_remove_reports_missing_identity_warning(tmp_path: Path) -> None:
    ws = Workspace(root=tmp_path, **FakeProviders(username="alice").dependencies())

    _, warning = ws.identity.set("github.com/alice", remove=True)

    assert warning == "No identity configured for github.com."
