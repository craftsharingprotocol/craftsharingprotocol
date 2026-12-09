"""Offline server discovery and URI routing for CLI consumers."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from csp.cli import app
from tests.config_helpers import config_file, write_config

runner = CliRunner()


def invoke(root: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", "servers", "list", *args])


def test_list_reads_only_registry_and_omits_command_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Listing servers must not start a process")

    monkeypatch.setattr("subprocess.Popen", forbidden)
    raw = (
        "# Local choices\nservers:\n  team:\n    uri_prefixes: [csp+https://github.com/, csp+https://code.example.com/]\n"
        "    command: [missing-backend, private-argument]\n"
    )
    path = config_file(tmp_path, "servers.yml")
    path.write_text(raw)
    result = invoke(tmp_path)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"servers": [{"name": "team", "schemes": ["csp+https"]}]}
    assert "private-argument" not in result.output
    assert path.read_text() == raw
    assert sorted(item.name for item in (tmp_path / "vault").rglob("*")) == ["config", "servers.yml"]


@pytest.mark.parametrize("raw", [None, "", "servers: {}"])
def test_missing_or_empty_registry_is_empty(tmp_path: Path, raw: str | None) -> None:
    path = config_file(tmp_path, "servers.yml")
    if raw is not None:
        path.write_text(raw)
    result = invoke(tmp_path)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"servers": []}
    assert path.exists() == (raw is not None)


@pytest.mark.parametrize("raw", ["servers: [", "servers: []", "schema_version: 99", "servers: {bad: {scheme: file}}"])
def test_invalid_registry_fails_without_rewriting(tmp_path: Path, raw: str) -> None:
    path = config_file(tmp_path, "servers.yml")
    path.write_text(raw)
    result = invoke(tmp_path)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_text() == raw


def test_store_filter_respects_registration_prefixes(tmp_path: Path) -> None:
    entry = {"command": ["unavailable"]}
    servers = {
        "team": entry | {"uri_prefixes": ["csp+https://github.com/team/"]},
        "other": entry | {"uri_prefixes": ["csp+https://github.com/other/"]},
    }
    write_config(tmp_path, "servers.yml", yaml.safe_dump({"servers": servers}, sort_keys=False))
    result = invoke(tmp_path, "--store-uri", "csp+https://github.com/team/crafts")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"servers": [{"name": "team", "schemes": ["csp+https"]}]}
    empty = invoke(tmp_path, "--store-uri", "csp+https://github.com/team-other/crafts")
    assert empty.exit_code == 0
    assert json.loads(empty.stdout) == {"servers": []}
    assert invoke(tmp_path, "--store-uri", "file:///etc").exit_code == 1
