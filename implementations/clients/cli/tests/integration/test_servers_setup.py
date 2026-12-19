"""Preset registration, subprocess capability checks, and preservation of local configuration."""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from csp.cli import app
from csp.formats.servers import StdioServerDef
from csp.workspace.providers.servers_fs import ServersFileSystemProvider
from tests.config_helpers import config_file

runner = CliRunner()


@pytest.fixture
def backend_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "bin"
    directory.mkdir()
    gh = directory / "gh"
    gh.write_text("#!/bin/sh\nexit 97\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join((str(directory), str(Path(sys.executable).parent), os.environ["PATH"])))
    monkeypatch.setenv("CSP_GITHUB_CACHE", "0")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


def invoke(root: Path, *args: str):
    return runner.invoke(app, ["--workspace", str(root), "--output", "json", "servers", "add", *args])


@pytest.mark.parametrize(
    ("hosts", "arguments"),
    [
        ([], ["--host", "github.com"]),
        (["CODE.EXAMPLE.COM"], ["--host", "code.example.com"]),
        (
            ["github.com", "code.example.com", "GITHUB.COM"],
            ["--host", "code.example.com", "--host", "github.com"],
        ),
    ],
)
def test_add_checks_real_backend_and_generates_registration(
    tmp_path: Path, backend_path: None, hosts: list[str], arguments: list[str]
) -> None:
    root = tmp_path / "workspace"
    args = [argument for host in hosts for argument in ("--host", host)]
    result = invoke(root, "github", *args)

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload == {
        "server": "github",
        "path": str(config_file(root, "servers.yml")),
        "created": True,
        "next_command": 'csp craft search "your query"',
    }
    data = yaml.safe_load((config_file(root, "servers.yml")).read_text())
    assert data["schema_version"] == 1
    assert data["servers"]["github"] == {
        "transport": "stdio",
        "uri_prefixes": sorted({f"csp+https://{host.lower()}/" for host in (hosts or ["github.com"])}),
        "command": [str(Path(sys.executable).parent / "csp-backend-github"), "serve", "--stdio", *arguments],
    }
    assert not (root / "stores.yml").exists()


def test_identical_registration_does_not_rewrite_file(tmp_path: Path, backend_path: None) -> None:
    assert invoke(tmp_path, "github").exit_code == 0
    path = config_file(tmp_path, "servers.yml")
    path.write_text("# My backends\n" + path.read_text())
    before = path.read_bytes()
    modified = path.stat().st_mtime_ns

    result = invoke(tmp_path, "github")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["created"] is False
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == modified


def test_different_registration_is_not_replaced(tmp_path: Path, backend_path: None) -> None:
    path = config_file(tmp_path, "servers.yml")
    before = "servers:\n  github:\n    uri_prefixes: [csp+https://]\n    command: [custom-backend]\n"
    path.write_text(before)

    result = invoke(tmp_path, "github")

    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert "already differs" in error
    assert "review that entry" in error
    assert "run `csp servers remove github`" in error
    assert "`csp servers add github` again with every --host" in error
    assert result.stderr == ""
    assert path.read_text() == before


@pytest.mark.parametrize("raw", ["servers: [", "- not-a-mapping", "servers: []", "schema_version: 99"])
def test_invalid_registry_is_preserved(tmp_path: Path, raw: str) -> None:
    path = config_file(tmp_path, "servers.yml")
    path.write_text(raw)

    result = invoke(tmp_path, "github")

    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert path.read_text() == raw


@pytest.mark.parametrize("host", ["https://github.com", "github.com/owner", "", "--other-option"])
def test_invalid_host_does_not_create_registry(tmp_path: Path, host: str) -> None:
    result = invoke(tmp_path, "github", f"--host={host}")
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {"error": "GitHub addressing requires valid hosts"}
    assert result.stderr == ""
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


def test_unsupported_preset_is_a_usage_error(tmp_path: Path) -> None:
    result = invoke(tmp_path, "unknown")
    assert result.exit_code == 2
    assert "supported backend presets: github, file" in result.output
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


@pytest.mark.parametrize("backend", ["github", "file"])
def test_missing_executable_has_install_guidance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    args = ["--root", str(tmp_path)] if backend == "file" else []
    result = invoke(tmp_path, backend, *args)
    assert result.exit_code == 1
    assert f"Install csp-backend-{backend}" in result.stderr
    assert f"next to {tmp_path} or on PATH" in result.stderr
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "TransportError"
    assert error["message"] == "backend process could not start"
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


@pytest.mark.parametrize(
    "discovery",
    [
        {"openrpc": "1.4.1", "info": {"title": "incompatible", "version": "0.20.0"}, "methods": []},
        {"openrpc": "1.4.1", "info": {"title": "incomplete", "version": "0.19.0"}, "methods": []},
    ],
)
def test_incompatible_backend_does_not_save_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discovery: dict
) -> None:
    from csp_backend_github.factory import BackendFactory
    from csp_sdk.backend import StdioRegistration

    original = BackendFactory.github_stdio
    source = (
        "import json, sys; request = json.loads(sys.stdin.readline()); "
        f"print(json.dumps({{'jsonrpc': '2.0', 'id': request['id'], 'result': {discovery!r}}}), flush=True); "
        "sys.stdin.read()"
    )
    registration = StdioRegistration(addressing=original().addressing, command=(sys.executable, "-c", source))
    monkeypatch.setattr(BackendFactory, "github_stdio", staticmethod(lambda: registration))

    result = invoke(tmp_path, "github")

    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    expected = "UnsupportedRpcVersion" if discovery["info"]["version"] == "0.20.0" else "MissingRequiredMethod"
    assert error["code"] == expected
    assert result.stderr == ""
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


def test_provider_preserves_other_entries_and_extensions(tmp_path: Path) -> None:
    path = config_file(tmp_path, "servers.yml")
    other = {"uri_prefixes": ["csp+file://"], "command": ["local-backend"], "timeout": 12, "custom-option": "retain"}
    path.write_text(yaml.safe_dump({"servers": {"local": other}, "custom-root": "retain"}))
    provider = ServersFileSystemProvider(tmp_path / "vault" / "config")

    assert provider.add("github", StdioServerDef(uri_prefixes=["csp+https://"], command=["backend"])) is True

    raw = yaml.safe_load(path.read_text())
    assert raw["servers"]["local"] == other
    assert raw["custom-root"] == "retain"
    assert provider.load().servers["github"].command == ["backend"]


def test_empty_registry_can_be_initialized(tmp_path: Path) -> None:
    path = config_file(tmp_path, "servers.yml")
    path.write_text("")
    provider = ServersFileSystemProvider(tmp_path / "vault" / "config")
    assert provider.add("github", StdioServerDef(uri_prefixes=["csp+https://"], command=["backend"])) is True
    assert provider.load().servers["github"].uri_prefixes == ["csp+https://"]


def test_launch_arguments_do_not_expand_client_trust() -> None:
    from csp_sdk.model.identity import StoreUri

    from csp.ops.backend_connection import serves_store

    entry = StdioServerDef(
        uri_prefixes=["csp+https://github.com/"],
        command=["csp-backend-github", "serve", "--stdio", "--host", "new.example.com"],
    )
    assert not serves_store("github", entry, StoreUri("csp+https://new.example.com/team/store"))
    assert serves_store("github", entry, StoreUri("csp+https://github.com/team/store"))


@pytest.mark.parametrize("scheme", ["gh", "gh+https", "file"])
def test_registrations_reject_obsolete_resource_schemes(tmp_path: Path, scheme: str) -> None:
    path = config_file(tmp_path, "servers.yml")
    path.write_text(yaml.safe_dump({"servers": {"old": {"uri_prefixes": [scheme + "://"], "command": ["backend"]}}}))
    with pytest.raises(ValueError, match="uri_prefixes"):
        ServersFileSystemProvider(tmp_path / "vault" / "config").load()


def test_plain_output_reports_location_and_next_command(tmp_path: Path, backend_path: None) -> None:
    result = runner.invoke(app, ["--workspace", str(tmp_path), "--output", "plain", "servers", "add", "github"])
    assert result.exit_code == 0, result.output
    assert f"Added: github in {tmp_path / 'vault' / 'config' / 'servers.yml'}" in result.stdout
    assert 'Next: csp craft search "your query"' in result.stdout


def test_empty_federated_search_suggests_setup(tmp_path: Path) -> None:
    result = runner.invoke(app, ["--workspace", str(tmp_path), "craft", "search", "retry"])
    assert result.exit_code == 1
    assert "csp servers add github" in result.stderr


@pytest.mark.parametrize("args", [["servers"], ["servers", "add"]])
def test_help_needs_no_backend(args: list[str]) -> None:
    result = runner.invoke(app, [*args, "--help"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("users", [[], ["work.example/alice"]])
def test_add_file_checks_real_backend_and_searches(
    tmp_path: Path, backend_path: None, monkeypatch: pytest.MonkeyPatch, users: list[str]
) -> None:
    from csp.ops.federated_search import federated_search

    directory = tmp_path / "team crafts"
    directory.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    workspace = tmp_path / "workspace"
    monkeypatch.chdir(tmp_path)
    readme = Path(__file__).resolve().parents[5] / "implementations/backends/file/README.md"
    example = next(line for line in readme.read_text().splitlines() if line.startswith("[`csp servers add file "))
    command = shlex.split(example.split("`")[1])
    args = ["team crafts" if value == "/srv/crafts" else value for value in command[4:]]
    args.extend(["--root", str(other), "--root", str(directory)])
    args.extend(arg for user in users for arg in ("--user-uri", user))

    result = invoke(workspace, "file", *args)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["server"] == "file"
    entry = ServersFileSystemProvider(workspace / "vault" / "config").load().servers["file"]
    assert entry.schemes == ("csp+file",)
    assert not entry.is_github
    assert entry.command == [
        str(Path(sys.executable).parent / "csp-backend-file"),
        "serve",
        "--stdio",
        "--root",
        str(directory),
        "--root",
        str(other),
        *(arg for user in sorted(set(users)) for arg in ("--user-uri", user)),
    ]
    report = federated_search({"file": entry}, "retry")
    assert report.errors == []
    assert report.hits == []
    assert list(directory.iterdir()) == []
    assert list(other.iterdir()) == []
    before = (config_file(workspace, "servers.yml")).read_bytes()
    assert json.loads(invoke(workspace, "file", *args).stdout)["created"] is False
    assert (config_file(workspace, "servers.yml")).read_bytes() == before


def test_file_preserves_github_and_refuses_changed_roots(tmp_path: Path, backend_path: None) -> None:
    workspace = tmp_path / "workspace"
    assert invoke(workspace, "github").exit_code == 0
    provider = ServersFileSystemProvider(workspace / "vault" / "config")
    github = provider.load().servers["github"]
    assert invoke(workspace, "file", "--root", str(tmp_path)).exit_code == 0
    assert provider.load().servers["github"] == github
    before = provider.path.read_bytes()
    result = invoke(workspace, "file", "--root", str(workspace))
    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert "already differs" in error
    assert "run `csp servers remove file`" in error
    assert "`csp servers add file` again with every --root and the --user-uri" in error
    assert result.stderr == ""
    assert provider.path.read_bytes() == before


@pytest.mark.parametrize(
    "args",
    [
        ["file"],
        ["file", "--root", ".", "--host", "github.com"],
        ["github", "--root", "."],
        ["github", "--user-uri", "github.com/alice"],
    ],
)
def test_preset_options_are_validated(tmp_path: Path, args: list[str]) -> None:
    result = invoke(tmp_path, *args)
    assert result.exit_code == 2
    assert not (tmp_path / "vault" / "config" / "servers.yml").exists()


@pytest.mark.parametrize("invalid", ["missing", "not-directory", "user"])
def test_invalid_file_registration_is_not_saved(tmp_path: Path, invalid: str) -> None:
    path = tmp_path / "not-directory"
    path.touch()
    root = tmp_path if invalid == "user" else tmp_path / invalid
    args = ["--user-uri", "invalid"] if invalid == "user" else []
    result = invoke(tmp_path / "workspace", "file", "--root", str(root), *args)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]
    assert result.stderr == ""
    assert not (tmp_path / "workspace" / "servers.yml").exists()


@pytest.mark.parametrize("prefixes", [None, [], ["csp+https://github.com/alice/store"]])
def test_registration_requires_nonempty_uri_prefixes(prefixes: list[str] | None) -> None:
    entry = {"command": ["never-run"]}
    if prefixes is not None:
        entry["uri_prefixes"] = prefixes
    with pytest.raises(ValueError, match="uri_prefixes"):
        StdioServerDef.model_validate(entry)


@pytest.mark.parametrize("field", ["scheme", "schemes", "scope"])
def test_registration_rejects_removed_options_even_with_valid_prefixes(field: str) -> None:
    from jsonschema import Draft202012Validator

    entry = {"uri_prefixes": ["csp+https://github.com/"], "command": ["never-run"], field: "csp+https"}
    with pytest.raises(ValueError, match="remove scheme, schemes, and scope"):
        StdioServerDef.model_validate(entry)
    assert not Draft202012Validator(StdioServerDef.model_json_schema()).is_valid(entry)


def test_registration_routes_disjoint_https_prefixes_and_preserves_path_case() -> None:
    from csp_sdk.model.identity import StoreUri

    from csp.ops.backend_connection import serves_store

    github = StdioServerDef(uri_prefixes=["csp+https://github.com/"], command=["never-run"])
    custom = StdioServerDef(uri_prefixes=["csp+https://CRAFTS.EXAMPLE.COM/Team/"], command=["never-run"])
    assert custom.schemes == github.schemes == ("csp+https",)
    assert serves_store("github", github, StoreUri("csp+https://github.com/ALICE/Store"))
    assert not serves_store("custom", custom, StoreUri("csp+https://github.com/alice/store"))
    assert serves_store("custom", custom, StoreUri("csp+https://crafts.example.com/Team/store"))
    assert not serves_store("custom", custom, StoreUri("csp+https://crafts.example.com/team/store"))


def test_github_prefixes_are_literal() -> None:
    from csp_sdk.model.identity import StoreUri

    from csp.ops.backend_connection import serves_store

    entry = StdioServerDef(
        uri_prefixes=["csp+https://GITHUB.COM/ServiceNow/"],
        command=["never-run"],
    )
    assert serves_store("github", entry, StoreUri("csp+https://github.com/ServiceNow/Crafts"))
    assert not serves_store("github", entry, StoreUri("csp+https://github.com/SERVICENOW/Crafts"))
    assert not serves_store("github", entry, StoreUri("csp+https://github.com/ServiceNowOther/Crafts"))


def test_add_file_root_preserves_the_uri_separator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import nullcontext

    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", lambda registration: nullcontext())
    result = invoke(tmp_path, "file", "--root", "/")
    assert result.exit_code == 0, result.output
    entry = ServersFileSystemProvider(tmp_path / "vault" / "config").load().servers["file"]
    assert entry.uri_prefixes == ["csp+file:///"]


def test_file_preset_registers_the_full_path_of_the_executable(tmp_path: Path, backend_path: None) -> None:
    root = tmp_path / "workspace"
    store_root = tmp_path / "stores"
    store_root.mkdir()

    result = invoke(root, "file", "--root", str(store_root))

    assert result.exit_code == 0, result.output
    command = yaml.safe_load((config_file(root, "servers.yml")).read_text())["servers"]["file"]["command"]
    assert command[0] == str(Path(sys.executable).parent / "csp-backend-file")


def test_executable_beside_the_interpreter_is_found_without_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from csp.ops.executables import resolve_executable

    bin_dir = tmp_path / "tool" / "bin"
    bin_dir.mkdir(parents=True)
    script = bin_dir / "csp-backend-example"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setenv("PATH", str(tmp_path))

    assert resolve_executable(("csp-backend-example", "serve")) == (str(script), "serve")


def test_executable_on_path_is_found_when_not_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from csp.ops.executables import resolve_executable

    path_dir = tmp_path / "onpath"
    path_dir.mkdir()
    script = path_dir / "csp-backend-example"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "elsewhere" / "python"))
    monkeypatch.setenv("PATH", str(path_dir))

    assert resolve_executable(("csp-backend-example",)) == (str(script),)


def test_a_command_that_names_a_path_or_is_not_found_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from csp.ops.executables import resolve_executable

    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    monkeypatch.setenv("PATH", str(tmp_path))

    assert resolve_executable(("/opt/backends/custom", "serve")) == ("/opt/backends/custom", "serve")
    assert resolve_executable(("missing-backend", "serve")) == ("missing-backend", "serve")
