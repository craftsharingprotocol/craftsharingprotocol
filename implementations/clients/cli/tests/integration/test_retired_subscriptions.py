"""Public boundaries for retired clone subscriptions."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from csp_sdk.model.identity import StoreUri
from typer.testing import CliRunner

from csp.cli import app
from csp.workspace.providers.stores_fs import StoresFileSystemProvider


@pytest.mark.parametrize(
    "command",
    [
        ["store", "pull"],
        ["store", "subscribe"],
        ["store", "unsubscribe"],
        ["store", "list", "--subscriptions"],
        ["craft", "delta", "compute"],
        ["craft", "import", "gather"],
        ["craft", "discover", "retry", "--subscriptions"],
        ["craft", "search", "retry", "--scope", "subscribed"],
        ["status", "line", "--subs"],
    ],
)
def test_retired_commands_fail_without_creating_workspace(tmp_path, command):
    workspace = tmp_path / "workspace"
    result = CliRunner().invoke(app, ["--workspace", str(workspace), *command])
    assert result.exit_code == 2, result.output
    assert not workspace.exists()


def test_installed_cli_rejects_gather_without_initializing_business_state(tmp_path):
    workspace = tmp_path / "workspace"
    entrypoint = Path(sys.executable).with_name("csp.exe" if os.name == "nt" else "csp")
    result = subprocess.run(
        [str(entrypoint), "--workspace", str(workspace), "craft", "import", "gather"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    for name in ("config.yml", "stores.yml", "vault/config", "stores"):
        assert not (workspace / name).exists()


def test_existing_reader_keeps_registration_without_inferring_source_trust(tmp_path):
    registry = tmp_path / "stores.yml"
    registry.write_text(
        "schema_version: 4\nstores:\n  csp+https://github.com/alice/crafts:\n"
        "    uri: csp+https://github.com/alice/crafts\n    role: reader\n    alias: team\n"
        "    synced_at: '2026-11-01'\n    synced_revision: abc1234\n"
    )
    retained = tmp_path / "stores" / "existing" / "notes.txt"
    retained.parent.mkdir(parents=True)
    retained.write_bytes(b"local work\n")
    provider = StoresFileSystemProvider(tmp_path)
    (selected,) = provider.registrations()
    assert selected.uri == StoreUri("csp+https://github.com/alice/crafts")
    assert selected.alias == "team"
    assert not selected.source and not selected.trusted and not selected.destination
    provider.configure(selected)
    entry = yaml.safe_load(registry.read_text())["stores"]["csp+https://github.com/alice/crafts"]
    assert "role" not in entry
    assert "synced_at" not in entry and "synced_revision" not in entry
    assert retained.read_bytes() == b"local work\n"
