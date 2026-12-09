"""Tests for ops/verified_fetch and the fetched materialization provider."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from csp_sdk.client.state import FileIndexState
from csp_sdk.errors import (
    DeletedError,
    NotFoundError,
    Resource,
    TransportError,
    UnsupportedRpcVersionError,
    describe,
    document,
)
from csp_sdk.model.index import encode_index

from csp.ops.verified_fetch import verified_fetch
from csp.workspace.providers.fetched_fs import FetchedFileSystemProvider
from csp.workspace.providers.servers_fs import ServersFileSystemProvider
from tests.config_helpers import write_config
from tests.fetch_helpers import scratch_beside

CRAFT_ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
URI = f"csp+https://github.com/servicenow/csp-published-hello#{CRAFT_ID}"

FILES = {
    "CRAFT.md": b"---\ncsp_spec: '0.19.0'\nid: " + CRAFT_ID.encode() + b"\n---\n# hello\n",
}


def _manifest_bytes() -> bytes:
    content = FILES["CRAFT.md"]
    document = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
    return json.dumps({"csp_spec": "0.19.0", "craft_document": document}).encode()


CRAFT_MANIFEST_FILENAME = _manifest_bytes()
DIGEST = "sha256:" + hashlib.sha256(CRAFT_MANIFEST_FILENAME).hexdigest()
HEX = DIGEST.removeprefix("sha256:")


def _servers(tmp_path: Path, servers: dict):
    root = tmp_path / ".csp"
    root.mkdir(parents=True, exist_ok=True)
    write_config(root, "servers.yml", yaml.safe_dump({"servers": servers}))
    return ServersFileSystemProvider(root / "vault" / "config").load().servers


def _uri(value=URI):
    from csp_sdk.model.identity import CraftUri

    return CraftUri.parse(value)


def _client():
    from csp_sdk.client.client import FetchedCraft
    from csp_sdk.model.revision import CraftContent, FileRecord, Manifest

    manifest = Manifest(DIGEST, {p: FileRecord(**_record(c)) for p, c in FILES.items()})
    revision = CraftContent(manifest, SimpleNamespace(id=CRAFT_ID), "# hello\n")
    craft = FetchedCraft(
        _uri(),
        SimpleNamespace(revisions={DIGEST: SimpleNamespace(source=None)}),
        revision,
        "clear",
        None,
    )
    return SimpleNamespace(fetch_content=lambda uri, **kwargs: craft)


def _patch_connect(monkeypatch: pytest.MonkeyPatch, mapping: dict, calls: list | None = None):
    @contextmanager
    def fake_connect(registrations, state, **kwargs):
        (name,) = registrations
        if calls is not None:
            calls.append(name)
        value = mapping[name]
        if isinstance(value, Exception):
            raise value
        yield value

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", fake_connect)


def _record(content: bytes, *, executable: bool = False) -> dict:
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
        "media_type": "text/markdown",
        "executable": executable,
    }


@pytest.mark.parametrize("prefixes", [["csp+https://"], ["csp+https://github.com/"]])
def test_routes_to_matching_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefixes: list[str]) -> None:
    servers = _servers(
        tmp_path,
        {
            "gh": {"transport": "stdio", "uri_prefixes": prefixes, "command": ["serve"]},
            "demo": {"transport": "stdio", "uri_prefixes": ["csp+demo://"], "command": ["serve"]},
        },
    )
    calls = []
    _patch_connect(monkeypatch, {"gh": _client(), "demo": _client()}, calls)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert calls == ["gh"]
    assert report.server == "gh"
    assert report.errors == []


def test_no_server_for_scheme_is_a_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers = _servers(
        tmp_path, {"demo": {"transport": "stdio", "uri_prefixes": ["csp+demo://"], "command": ["serve"]}}
    )
    calls = []
    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", lambda *a, **kw: calls.append(a) or None)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert report.craft is None
    assert calls == []
    assert report.errors[0].error.code == "UnsupportedScheme"
    assert report.errors[0].error.reason == "backend_scope_mismatch"
    assert report.errors[0].store == _uri().store


def test_same_scheme_routes_only_to_the_registered_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers = _servers(
        tmp_path,
        {
            name: {"uri_prefixes": [f"csp+https://{host}/"], "command": ["serve"]}
            for name, host in (("github", "github.com"), ("native", "api.example.com"))
        },
    )
    calls = []
    _patch_connect(monkeypatch, {"github": _client(), "native": _client()}, calls)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert calls == ["github"]
    assert report.server == "github" and report.errors == []


def test_multiple_servers_for_scheme_fail_before_connecting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers = _servers(
        tmp_path,
        {name: {"uri_prefixes": ["csp+https://"], "command": ["never-run"]} for name in ("first", "second")},
    )
    calls = []
    monkeypatch.setattr("csp_sdk.client.stdio.open_stdio", lambda *args, **kwargs: calls.append(args))
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert report.craft is None
    assert report.server is None
    assert report.errors[0].error.message == "connections first and second have overlapping scopes"
    assert calls == []
    assert not (tmp_path / "i").exists()
    assert not (tmp_path / "f").exists()


@pytest.mark.parametrize("output", ["rich", "plain", "json"])
def test_show_without_a_server_suggests_setup(tmp_path: Path, output: str) -> None:
    from typer.testing import CliRunner

    from csp.cli import app

    workspace = tmp_path / ".csp"
    result = CliRunner().invoke(app, ["--workspace", str(workspace), "--output", output, "craft", "show", URI])

    assert result.exit_code == 1
    from csp_sdk.backend.addressing import scope_mismatch

    error = scope_mismatch()
    if output == "json":
        assert json.loads(result.stdout) == {
            "craft": URI,
            "errors": [{"server": "-", "store": str(_uri().store), "error": document(error)}],
        }
        assert result.stderr == ""
    else:
        assert f"ERROR: fetch failed: {describe(error)}\n" in result.stderr
        assert result.stdout == ""
    assert not (workspace / "vault" / "config" / "servers.yml").exists()
    assert not (workspace / ".cache" / "crafts").exists()


def test_connect_error_is_a_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})
    _patch_connect(monkeypatch, {"gh": TransportError("spawn failed")})
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert report.craft is None
    assert "spawn failed" in report.errors[0].error.message


def test_incompatible_binding_records_suspension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stamp = "2026-09-22T13:07:00.000Z"
    uri = _uri()
    index = encode_index(
        {
            "csp_spec": "0.19.0",
            "id": uri.id,
            "default_revision_digest": DIGEST,
            "updated_at": stamp,
            "revisions": {DIGEST: {"by": "github.com/alice", "published_at": stamp}},
        },
        uri.store,
    )
    state = FileIndexState(tmp_path / "i")
    state.accept(uri.store, index)
    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})
    error = UnsupportedRpcVersionError("incompatible binding")
    _patch_connect(monkeypatch, {"gh": error})

    report = verified_fetch(
        servers,
        uri,
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )

    assert report.craft is None
    assert report.errors[0].error is error
    assert state.get(uri.store, uri.id) == index
    assert state.is_incompatible(uri)


def test_fetch_error_is_a_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    error = NotFoundError("craft absent", resource=Resource(kind="craft"))

    def _projection(uri, **kwargs):
        raise error

    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})

    @contextmanager
    def fake_connect(registrations, state, **kwargs):
        yield SimpleNamespace(fetch_content=_projection)

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", fake_connect)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert report.craft is None
    assert report.errors[0].error is error
    assert report.errors[0].error.message == error.message


def test_deleted_craft_discards_local_copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _projection(uri, **kwargs):
        raise DeletedError("Craft was deleted", resource=Resource(kind="craft"))

    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})

    @contextmanager
    def fake_connect(registrations, state, **kwargs):
        yield SimpleNamespace(fetch_content=_projection)

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", fake_connect)
    fetched = FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f"))
    fetched.materialize(CRAFT_ID, DIGEST, [SimpleNamespace(path="CRAFT.md", content=b"held", executable=False)])
    report = verified_fetch(servers, _uri(), state_root=tmp_path / "i", fetched=fetched)
    assert report.errors[0].error.code == "Deleted"
    assert fetched.read_file(CRAFT_ID, DIGEST, "CRAFT.md") is None


def test_deleted_revision_discards_only_its_local_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _projection(uri, **kwargs):
        raise DeletedError("revision was deleted", resource=Resource(kind="revision"))

    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})

    @contextmanager
    def fake_connect(registrations, state, **kwargs):
        yield SimpleNamespace(fetch_content=_projection)

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", fake_connect)
    fetched = FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f"))
    other = "sha256:" + "1" * 64
    for digest in (DIGEST, other):
        fetched.materialize(CRAFT_ID, digest, [SimpleNamespace(path="CRAFT.md", content=b"held", executable=False)])
    pinned = _uri(f"{URI}@{DIGEST}")
    report = verified_fetch(servers, pinned, state_root=tmp_path / "i", fetched=fetched)
    assert report.errors[0].error.code == "Deleted"
    assert fetched.read_file(CRAFT_ID, DIGEST, "CRAFT.md") is None
    assert fetched.read_file(CRAFT_ID, other, "CRAFT.md") == b"held"


def test_pinned_uri_passes_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def _projection(uri, **kwargs):
        seen["uri"] = str(uri)
        return _client().fetch_content(uri)

    servers = _servers(tmp_path, {"gh": {"transport": "stdio", "uri_prefixes": ["csp+https://"], "command": ["serve"]}})

    @contextmanager
    def fake_connect(registrations, state, **kwargs):
        yield SimpleNamespace(fetch_content=_projection)

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", fake_connect)
    verified_fetch(
        servers,
        _uri(URI + "@" + DIGEST),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert seen["uri"] == URI + "@" + DIGEST


class TestFetchedProvider:
    def test_materializes_verified_files(self, tmp_path: Path) -> None:
        provider = FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f"))
        files = [
            SimpleNamespace(path=p, content=c, executable=e)
            for p, c, e in [("CRAFT.md", b"id: x", False), ("content/scripts/run.sh", b"echo hi", True)]
        ]
        directory = provider.materialize(CRAFT_ID, DIGEST, files)
        assert directory == tmp_path / "f" / CRAFT_ID / "revisions" / HEX
        assert (directory / "CRAFT.md").read_bytes() == b"id: x"
        script = directory / "content" / "scripts" / "run.sh"
        assert script.read_bytes() == b"echo hi"
        assert script.stat().st_mode & 0o111

    def test_existing_dir_is_merged(self, tmp_path: Path) -> None:
        provider = FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f"))
        directory = provider.revision_dir(CRAFT_ID, DIGEST)
        (directory / "content").mkdir(parents=True)
        (directory / "content" / "cached.md").write_bytes(b"cached")
        files = [SimpleNamespace(path="content/extra.md", content=b"new", executable=False)]
        assert provider.materialize(CRAFT_ID, DIGEST, files) == directory
        assert (directory / "content" / "cached.md").read_bytes() == b"cached"
        assert (directory / "content" / "extra.md").read_bytes() == b"new"

    def test_rejects_unsafe_ids(self, tmp_path: Path) -> None:
        provider = FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f"))
        with pytest.raises(ValueError):
            provider.revision_dir("../escape", "sha256:" + "a" * 64)
        with pytest.raises(ValueError):
            provider.revision_dir("craft_x", "short")


def test_show_json_documents_fetch_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.results import BackendFailure
    from csp.ops.verified_fetch import VerifiedFetchReport

    error = NotFoundError("craft absent", resource=Resource(kind="craft"))
    report = VerifiedFetchReport(_uri(), "gh", errors=[BackendFailure("gh", error, _uri().store)])
    monkeypatch.setattr("csp.ops.verified_fetch.verified_fetch", lambda *args, **kwargs: report)

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path / ".csp"), "--output", "json", "craft", "show", URI])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["errors"] == [{"server": "gh", "store": str(_uri().store), "error": document(error)}]


def test_show_rejects_an_invalid_craft_uri_as_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from csp.cli import app

    monkeypatch.setattr("csp.ops.verified_fetch.verified_fetch", lambda *args, **kwargs: pytest.fail("fetched"))

    result = CliRunner().invoke(
        app,
        [
            "--workspace",
            str(tmp_path / ".csp"),
            "craft",
            "show",
            "csp+https://github.com/servicenow/store#not-a-craft",
        ],
    )

    assert result.exit_code == 2
    assert "Invalid value" in result.output


def test_show_lists_each_fetch_fault_on_its_own_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.results import BackendFailure
    from csp.ops.verified_fetch import VerifiedFetchReport

    error = NotFoundError("craft absent", resource=Resource(kind="craft"))
    faults = [BackendFailure("gh", error), BackendFailure("gh", TransportError("connection refused"))]
    report = VerifiedFetchReport(_uri(), "gh", errors=faults)
    monkeypatch.setattr("csp.ops.verified_fetch.verified_fetch", lambda *args, **kwargs: report)

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path / ".csp"), "craft", "show", URI])

    assert result.exit_code == 1
    assert (
        f"ERROR: fetch failed: {describe(error)}\n{describe(TransportError('connection refused'))}\n" in result.stderr
    )


@pytest.mark.parametrize("output", ["plain", "json"])
def test_show_refuses_a_revoked_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str) -> None:
    from csp_sdk.errors import RevokedError
    from typer.testing import CliRunner

    from csp.cli import app
    from csp.ops.verified_fetch import VerifiedFetchReport

    error = RevokedError("revision is revoked", resource=Resource(kind="revision"))

    def for_use() -> None:
        raise error

    index_document = {"id": "craft_test", "revisions": {}}
    index = SimpleNamespace(digest="sha256:" + "a" * 64, document=lambda: index_document)
    report = VerifiedFetchReport(_uri(), "gh", craft=SimpleNamespace(for_use=for_use, latest_index=index))
    monkeypatch.setattr("csp.ops.verified_fetch.verified_fetch", lambda *args, **kwargs: report)

    result = CliRunner().invoke(app, ["--workspace", str(tmp_path / ".csp"), "--output", output, "craft", "show", URI])

    assert result.exit_code == 1
    if output == "json":
        assert json.loads(result.stdout) == {
            "error": document(error),
            "craft": URI,
            "index_digest": index.digest,
            "index": index_document,
        }
        assert result.stderr == ""
    else:
        assert f"ERROR: {describe(error)}\n" in result.stderr


@pytest.mark.parametrize(
    ("unsupported", "code", "action"),
    [(False, "InvalidStoredData", "repair_store"), (True, "UnsupportedSpecVersion", "upgrade")],
)
def test_fetch_distinguishes_discovery_from_stored_content_validation(tmp_path, monkeypatch, unsupported, code, action):
    from csp_sdk.model.errors import InvalidDataError, UnsupportedSpecVersionError

    servers = _servers(tmp_path, {"gh": {"uri_prefixes": ["csp+https://"], "command": ["serve"]}})
    resource = Resource(kind="craft_metadata", path="CRAFT.md")
    model_error = UnsupportedSpecVersionError if unsupported else InvalidDataError
    cause = model_error("CRAFT.md", "private validation diagnostic", code="invalid_document", resource=resource)

    @contextmanager
    def invalid_discovery(*args, **kwargs):
        raise cause
        yield

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", invalid_discovery)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    assert report.errors[0].error.code == "ProtocolError"
    assert report.errors[0].error.__cause__ is cause
    assert "private validation diagnostic" not in json.dumps(report.errors[0].document())

    def invalid_content(*args, **kwargs):
        raise cause

    @contextmanager
    def stored_content(*args, **kwargs):
        yield SimpleNamespace(fetch_content=invalid_content)

    monkeypatch.setattr("csp.ops.backend_connection.connect_stdio", stored_content)
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    error = report.errors[0].error
    assert error.code == code
    assert error.action == action
    assert error.resource == resource
    if not unsupported:
        assert error.reason == "invalid_document"
    assert error.__cause__ is cause
    assert "private validation diagnostic" not in json.dumps(report.errors[0].document())


def test_fetch_configuration_errors_are_typed_before_startup(tmp_path, monkeypatch) -> None:
    servers = _servers(
        tmp_path,
        {
            "first": {"uri_prefixes": ["csp+https://"], "command": ["never-run"]},
            "second": {"uri_prefixes": ["csp+https://"], "command": ["never-run"]},
        },
    )
    monkeypatch.setattr(
        "csp.ops.backend_connection.connect_stdio", lambda *args, **kwargs: pytest.fail("invalid config started")
    )
    report = verified_fetch(
        servers,
        _uri(),
        state_root=tmp_path / "i",
        fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
    )
    error = report.errors[0].error
    assert error.code == "InvalidParameter"
    assert isinstance(error.__cause__, ValueError)
    assert "overlap" in error.message


def test_fetch_programming_value_errors_are_not_reclassified(tmp_path, monkeypatch) -> None:
    servers = _servers(tmp_path, {"gh": {"uri_prefixes": ["csp+https://"], "command": ["serve"]}})

    def invalid_operation(*args, **kwargs):
        raise ValueError("unexpected implementation defect")

    _patch_connect(monkeypatch, {"gh": SimpleNamespace(fetch_content=invalid_operation)})
    with pytest.raises(ValueError, match="unexpected implementation defect"):
        verified_fetch(
            servers,
            _uri(),
            state_root=tmp_path / "i",
            fetched=FetchedFileSystemProvider(tmp_path / "f", scratch_beside(tmp_path / "f")),
        )
