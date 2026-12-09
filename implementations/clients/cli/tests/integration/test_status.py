"""Tests for csp status service."""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
from pathlib import Path

import pytest
from csp_sdk.errors import PermissionDeniedError, TransportError, UnavailableError
from csp_sdk.model.identity import StoreUri
from typer.testing import CliRunner

from csp import __version__
from csp.cli import app
from csp.formats.servers import StdioServerDef
from csp.formats.store import StoreRegistration
from csp.ops.draft_store import draft_metadata
from csp.workflow.status import (
    AccessCheck,
    AccessReport,
    DraftsInfo,
    FailureClass,
    SessionsInfo,
    StatusReport,
    _agent_spawn,
    _backend_access,
    _backend_failure,
    _fetch_drafts,
    _fetch_servers_and_stores,
    _fetch_sessions,
    _fetch_workspace_version,
    _workspace_write,
    collect_access,
    collect_status,
)
from csp.workspace import Workspace


def _make_paths(tmp_path: Path) -> Workspace:
    root = tmp_path / ".csp"
    (root / "vault" / "crafts").mkdir(parents=True)
    (root / "vault" / "data" / "analytics").mkdir(parents=True)
    (root / "vault" / "sessions").mkdir(parents=True)
    (root / "csp-published" / "crafts").mkdir(parents=True)
    return Workspace(root=root)


# ---------------------------------------------------------------------------
# _fetch_workspace_version
# ---------------------------------------------------------------------------


def test_fetch_workspace_version(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    paths.version_fs_provider().write("1.2.3")
    assert _fetch_workspace_version(paths) == "1.2.3"


def test_fetch_workspace_version_missing(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    assert _fetch_workspace_version(paths) == "unknown"


# ---------------------------------------------------------------------------
# Store status
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _fetch_drafts
# ---------------------------------------------------------------------------


def test_fetch_drafts_counts_active_crafts(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    from tests.craft_helpers import write_craft, write_store

    revision = write_craft(tmp_path / "craft", name="my-craft")
    drafts = paths.draft_store_fs_provider()
    write_store(drafts.path(), drafts.uri(), revision)
    assert _fetch_drafts(paths) == DraftsInfo(total=1, active=1, deprecated=0)


def test_fetch_drafts_empty(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    paths.vault.stores_fs_provider().init()
    assert _fetch_drafts(paths) == DraftsInfo()


# ---------------------------------------------------------------------------
# _fetch_sessions
# ---------------------------------------------------------------------------


def test_fetch_sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from csp.workspace.providers.host_sessions_fs import SessionRef
    from tests.host_session_helpers import host_env, write_claude

    hosts = host_env(monkeypatch, tmp_path)
    paths = _make_paths(tmp_path)
    write_claude(hosts.projects, "sess-001", age=3600, now=time.time())
    write_claude(hosts.projects, "sess-002", age=3600, now=time.time())
    snapshot = paths.host_sessions_fs_provider().snapshot(SessionRef("claude", "sess-001"))
    paths.mining_fs_provider().record("claude", "sess-001", snapshot.revision, verified_at=snapshot.read_at)
    info = _fetch_sessions(paths)
    assert isinstance(info, SessionsInfo)
    assert info.total == 2
    assert info.unprocessed == 1


def test_fetch_sessions_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.host_session_helpers import host_env

    host_env(monkeypatch, tmp_path)
    paths = _make_paths(tmp_path)
    info = _fetch_sessions(paths)
    assert info.total == 0
    assert info.unprocessed == 0


# ---------------------------------------------------------------------------
# collect_status (integration, no GitHub API)
# ---------------------------------------------------------------------------


def test_collect_status_returns_report(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    paths.version_fs_provider().write("0.6.4")
    paths.events.path("csp.craft.loaded").write_text("")
    paths.vault.stores_fs_provider().init()

    report = collect_status(paths)
    assert isinstance(report, StatusReport)
    assert report.version == __version__
    assert report.workspace_version == "0.6.4"
    assert report.workspace == str(paths.root)
    assert report.drafts == DraftsInfo()
    assert len(report.stores) == 1
    assert report.stores[0].draft
    assert report.stores[0].error is not None


def test_status_reports_the_workspace_that_config_get_reports(tmp_path: Path) -> None:
    root = tmp_path / "custom workspace"
    root.mkdir()
    runner = CliRunner()

    def run(*args: str) -> str:
        result = runner.invoke(app, ["--workspace", str(root), *args])
        return result.stdout

    configured = run("--output", "plain", "config", "get", "csp.workspace").strip()

    assert configured.endswith("custom workspace")
    assert json.loads(run("--output", "json", "status"))["workspace"] == configured
    assert f"Workspace: {configured}\n" in run("--output", "plain", "status")


def test_collect_status_errors_captured(tmp_path: Path) -> None:
    """collect_status captures errors instead of raising."""
    paths = Workspace(root=tmp_path / "nonexistent")
    report = collect_status(paths)
    assert isinstance(report, StatusReport)
    assert report.workspace_version == "unknown"


@pytest.fixture
def rpc_workspace(tmp_path, monkeypatch):
    ws = _make_paths(tmp_path)
    ws.vault.stores_fs_provider().init()
    draft = ws.draft_store_fs_provider()
    metadata = draft.path() / ".csp_store" / "csp_store.json"
    metadata.parent.mkdir(parents=True, mode=0o700)
    metadata.write_bytes(draft_metadata(draft.uri(), ws.identity.choose_draft()))

    def forbidden(*args, **kwargs):
        pytest.fail("Status bypassed the CSP backend")

    for name in ("_check_auth", "_check_identity_coverage"):
        monkeypatch.setattr(f"csp.workflow.health.{name}", forbidden)
    return ws


def _github(ws, mode="normal", name="company", command=None):
    capture = ws.root / f"{name}.jsonl"
    ws.servers_fs_provider().add(
        name,
        StdioServerDef(
            uri_prefixes=["csp+https://"],
            identity="github",
            command=command
            or [
                sys.executable,
                str(Path(__file__).parents[1] / "fixtures" / "store_rpc_peer.py"),
                str(capture),
                mode,
            ],
            timeout=0.5 if mode == "timeout" else 30,
        ),
    )
    return capture


def _register(ws, uri="csp+https://github.com/alice/store", **settings):
    ws.vault.stores_fs_provider().configure(StoreRegistration(StoreUri(uri), **settings))


def test_status_resolves_stores_and_preserves_local_settings(rpc_workspace):
    ws = rpc_workspace
    capture = _github(ws)
    _register(ws, alias="work", source=True, trusted=True, destination=True, default_destination=True)
    servers, stores = _fetch_servers_and_stores(ws)
    assert [(s.name, s.error) for s in servers] == [("company", None), ("file", None)]
    work, draft = stores
    assert work.model_dump() == {
        "uri": "csp+https://github.com/alice/store",
        "alias": "work",
        "name": "store",
        "server": "company",
        "source": True,
        "trusted": True,
        "destination": True,
        "default_destination": True,
        "draft": False,
        "audience_scope": "personal",
        "error": None,
    }
    assert draft.draft and draft.audience_scope == "personal" and draft.error is None
    responses = [json.loads(line)["response"] for line in capture.read_text().splitlines()]
    assert len(responses) == 2  # Discovery and Resolve, with one connection.
    assert responses[-1]["result"]["store"]["metadata"]["uri"] == work.uri
    assert StatusReport(servers=servers, stores=stores).healthy


@pytest.mark.parametrize("mode", ["invalid-metadata", "mismatched-metadata", "permission", "unavailable"])
def test_store_failure_keeps_other_results(rpc_workspace, mode):
    ws = rpc_workspace
    _github(ws, mode)
    _register(ws)
    servers, stores = _fetch_servers_and_stores(ws)
    assert all(s.error is None for s in servers)
    assert stores[0].error is not None
    assert stores[0].audience_scope is None
    assert stores[1].draft and stores[1].error is None
    assert not StatusReport(servers=servers, stores=stores).healthy


def test_one_connection_resolves_multiple_stores_after_failure(rpc_workspace):
    ws = rpc_workspace
    capture = _github(ws)
    _register(ws, "csp+https://github.com/alice/missing")
    _register(ws)
    _, stores = _fetch_servers_and_stores(ws)
    assert stores[0].error is not None
    assert stores[1].audience_scope == "personal" and stores[1].error is None
    assert len(capture.read_text().splitlines()) == 3


@pytest.mark.parametrize("ambiguous", [False, True])
def test_status_reports_missing_or_ambiguous_routing(rpc_workspace, ambiguous):
    ws = rpc_workspace
    _register(ws)
    if ambiguous:
        _github(ws)
        _github(ws, name="other")
    servers, stores = _fetch_servers_and_stores(ws)
    assert stores[0].server is None
    assert "expected one backend" in str(stores[0].error)
    assert stores[-1].error is None
    assert not StatusReport(servers=servers, stores=stores).healthy


@pytest.mark.parametrize("mode", ["missing", "invalid", "timeout"])
def test_status_reports_server_startup_failures(rpc_workspace, mode):
    ws = rpc_workspace
    command = {
        "missing": ["/nonexistent/csp-status-backend"],
        "invalid": [sys.executable, "-c", "print('invalid rpc')"],
        "timeout": [sys.executable, "-c", "import time; time.sleep(10)"],
    }[mode]
    _github(ws, mode, command=command)
    _register(ws)
    servers, stores = _fetch_servers_and_stores(ws)
    assert servers[0].error is not None
    assert stores[0].error == servers[0].error
    assert stores[-1].error is None
    assert not StatusReport(servers=servers, stores=stores).healthy


def test_status_reports_protocol_incompatibility(rpc_workspace):
    ws = rpc_workspace
    _github(ws, "incompatible")
    _register(ws)
    servers, stores = _fetch_servers_and_stores(ws)
    assert servers[0].error is not None
    assert stores[0].error == servers[0].error
    assert stores[-1].error is None


@pytest.mark.parametrize("where", ["startup", "resolve"])
@pytest.mark.parametrize("error_kind", ["local", "unavailable", "unauthenticated"])
def test_status_preserves_backend_failures(rpc_workspace, monkeypatch, where, error_kind):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from csp_sdk.errors import (
        BackendDetail,
        ErrorReason,
        OperationError,
        Resource,
        UnauthenticatedError,
        UnavailableError,
        document,
    )

    from csp.workflow import status

    ws = rpc_workspace
    _github(ws)
    _register(ws)
    cause = OSError("underlying failure")
    error = {
        "unavailable": UnavailableError(
            "store unavailable",
            retry_after=30,
            resource=Resource(kind="store"),
            backend=BackendDetail(namespace="github", reason="rate_limited", metadata={"requestId": "request-123"}),
        ),
        "unauthenticated": UnauthenticatedError("credential changed", reason=ErrorReason.AUTHENTICATION_CHANGED),
        "local": RuntimeError("unexpected local failure"),
    }[error_kind]
    error.__cause__ = cause
    connect = status.connect_backends

    def resolve(uri):
        raise error

    @contextmanager
    def connection(servers, *args, **kwargs):
        if "company" in servers:
            if where == "startup":
                raise error
            yield SimpleNamespace(store_resolver=SimpleNamespace(resolve=resolve))
        else:
            with connect(servers, *args, **kwargs) as client:
                yield client

    monkeypatch.setattr(status, "connect_backends", connection)
    servers, stores = _fetch_servers_and_stores(ws)
    report = StatusReport(servers=servers, stores=stores)

    assert stores[0].error is error
    assert stores[0].error.__cause__ is cause
    assert servers[0].error is (error if where == "startup" else None)
    assert stores[0].server == "company"
    assert stores[1].draft and stores[1].error is None
    assert not report.healthy
    expected = document(error) if isinstance(error, OperationError) else str(error)
    assert report.model_dump(mode="json")["stores"][0]["error"] == expected
    assert json.loads(report.model_dump_json())["stores"][0]["error"] == expected


def test_status_lists_unused_servers_and_deduplicates_draft(rpc_workspace):
    ws = rpc_workspace
    _github(ws)
    _register(ws, str(ws.draft_store_fs_provider().uri()), alias="drafts", source=True)
    servers, stores = _fetch_servers_and_stores(ws)
    assert len(servers) == 2 and all(s.error is None for s in servers)
    assert len(stores) == 1
    assert stores[0].draft and stores[0].source and stores[0].alias == "drafts"


@pytest.mark.parametrize("output", ["plain", "rich", "json"])
@pytest.mark.parametrize("mode", ["normal", "permission"])
def test_status_cli_outputs_and_exit_code(rpc_workspace, monkeypatch, output, mode):
    ws = rpc_workspace
    _github(ws, mode)
    _register(ws, alias="work", destination=True, default_destination=True)
    monkeypatch.setattr("csp.workflow.status.run_health_checks", lambda *args, **kwargs: [])
    result = CliRunner().invoke(app, ["--workspace", str(ws.root), "--output", output, "status"])
    assert result.exit_code == (0 if mode == "normal" else 1), result.output
    if output == "json":
        report = json.loads(result.stdout)
        assert report["servers"][0]["name"] == "company"
        assert report["stores"][0]["alias"] == "work"
        assert report["default_destination"] == "csp+https://github.com/alice/store"
        assert report["healthy"] == (mode == "normal")
    else:
        assert "Servers:" in result.output and "Stores:" in result.output
        assert "company" in result.output and "csp+https://github.com/alice/store" in result.output
        assert "destination" in result.output
        assert ("valid" if mode == "normal" else "error:") in result.output
        assert f"Health: {'ok' if mode == 'normal' else 'failed'}" in result.output


def test_status_collection_errors_fail_health(tmp_path):
    ws = _make_paths(tmp_path)
    ws.servers_fs_provider().path.parent.mkdir(parents=True, exist_ok=True)
    ws.servers_fs_provider().path.write_text("servers: []")
    report = collect_status(ws)
    assert "backends" in report.errors
    assert not report.healthy


def test_status_collection_keeps_local_diagnostic_cause(tmp_path, monkeypatch):
    error = RuntimeError("version lookup failed")
    cause = OSError("underlying failure")
    error.__cause__ = cause

    def fail(ws):
        raise error

    monkeypatch.setattr("csp.workflow.status._fetch_workspace_version", fail)
    report = collect_status(_make_paths(tmp_path))

    assert report.errors["workspace_version"] is error
    assert report.errors["workspace_version"].__cause__ is cause
    assert report.model_dump(mode="json")["errors"]["workspace_version"] == "version lookup failed"
    assert not report.healthy


# ---------------------------------------------------------------------------
# collect_access
# ---------------------------------------------------------------------------


def _stub_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str | None) -> Path:
    from csp.providers.isolated_agent import runner

    binary = tmp_path / "agent-host"
    if body is not None:
        binary.write_text(f"#!/bin/sh\n{body}\n")
        binary.chmod(0o755)
    monkeypatch.setattr(runner, "detect_host", lambda *args, **kwargs: "claude")
    monkeypatch.setattr(runner, "_host_binary", lambda host: str(binary))
    return binary


def _by_name(report: AccessReport) -> dict[str, AccessCheck]:
    return {c.name: c for c in report.checks}


@pytest.mark.parametrize(
    ("code", "failure"),
    [
        (errno.EACCES, FailureClass.PERMISSION),
        (errno.EPERM, FailureClass.PERMISSION),
        (errno.EROFS, FailureClass.READ_ONLY_FS),
        (errno.ENOSPC, FailureClass.OTHER),
    ],
)
def test_workspace_write_classifies_os_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, failure: FailureClass
) -> None:
    def refuse(*args, **kwargs):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr("csp.workflow.status.tempfile.mkstemp", refuse)
    result = _workspace_write(_make_paths(tmp_path))
    assert (result.ok, result.failure) == (False, failure)
    assert os.strerror(code) in (result.error or "")


def test_workspace_write_leaves_no_file(tmp_path: Path) -> None:
    ws = _make_paths(tmp_path)
    before = sorted(p.name for p in ws.root.iterdir())
    assert _workspace_write(ws) == AccessCheck(name="workspace-write", ok=True)
    assert sorted(p.name for p in ws.root.iterdir()) == before


def test_workspace_write_reports_a_missing_workspace(tmp_path: Path) -> None:
    result = _workspace_write(Workspace(root=tmp_path / "absent"))
    assert (result.ok, result.failure) == (False, FailureClass.OTHER)


@pytest.mark.parametrize(
    ("error", "failure"),
    [
        (TransportError("backend process could not start"), FailureClass.PROCESS_START),
        (UnavailableError("upstream down"), FailureClass.NETWORK),
        (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), FailureClass.NETWORK),
        (TimeoutError("timed out"), FailureClass.NETWORK),
        (socket.gaierror(socket.EAI_NONAME, "no such host"), FailureClass.NETWORK),
        (PermissionError(errno.EACCES, "denied"), FailureClass.PERMISSION),
        (OSError(errno.EROFS, "read-only"), FailureClass.READ_ONLY_FS),
        (PermissionDeniedError("no access"), None),
        (ValueError("bad registration"), None),
    ],
)
def test_backend_failure_classifies_errors(error: BaseException, failure: FailureClass | None) -> None:
    assert _backend_failure(error) is failure


def test_backend_failure_follows_the_cause_chain() -> None:
    try:
        try:
            raise ConnectionResetError(errno.ECONNRESET, "reset")
        except OSError as cause:
            raise ValueError("wrapped") from cause
    except ValueError as error:
        assert _backend_failure(error) is FailureClass.NETWORK


def test_backends_available(rpc_workspace) -> None:
    ws = rpc_workspace
    _github(ws)
    assert _backend_access(ws) == [
        AccessCheck(name="backend:company", ok=True),
        AccessCheck(name="backend:file", ok=True),
    ]


@pytest.mark.parametrize(
    ("mode", "failure"),
    [("unavailable", FailureClass.NETWORK), ("missing", FailureClass.PROCESS_START)],
)
def test_backend_failures_carry_a_class(rpc_workspace, mode: str, failure: FailureClass) -> None:
    ws = rpc_workspace
    command = ["/nonexistent/csp-status-backend"] if mode == "missing" else None
    _github(ws, mode, command=command)
    _register(ws)
    results = _by_name(AccessReport(checks=_backend_access(ws)))
    assert (results["backend:company"].ok, results["backend:company"].failure) == (False, failure)
    assert results["backend:company"].error
    assert results["backend:file"].ok


@pytest.mark.parametrize("mode", ["permission", "invalid-metadata"])
def test_backend_that_answers_is_available_when_a_store_is_refused(rpc_workspace, mode: str) -> None:
    ws = rpc_workspace
    _github(ws, mode)
    _register(ws)
    assert _by_name(AccessReport(checks=_backend_access(ws)))["backend:company"].ok


@pytest.mark.parametrize("backends", [0, 2])
def test_store_without_exactly_one_backend_is_reported(rpc_workspace, backends: int) -> None:
    ws = rpc_workspace
    for index in range(backends):
        _github(ws, name=f"company{index}")
    _register(ws, alias="work")
    results = _by_name(AccessReport(checks=_backend_access(ws)))
    assert (results["store:work"].ok, results["store:work"].failure) == (False, FailureClass.OTHER)
    assert "expected one backend" in (results["store:work"].error or "")
    assert not AccessReport(checks=list(results.values())).ok


def test_backends_report_an_unreadable_registry(rpc_workspace) -> None:
    ws = rpc_workspace
    ws.servers_fs_provider().path.write_text("- not a mapping\n")
    results = _backend_access(ws)
    assert [(r.name, r.ok) for r in results] == [("backends", False)]
    assert results[0].failure is FailureClass.OTHER
    assert "must contain a mapping" in (results[0].error or "")


def test_agent_spawn_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_agent(tmp_path, monkeypatch, "echo 1.0.0")
    assert _agent_spawn() == AccessCheck(name="agent-spawn", ok=True)


def test_agent_spawn_runs_only_the_version_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "argv"
    _stub_agent(tmp_path, monkeypatch, f'echo "$@" > {log}')
    assert _agent_spawn().ok
    assert log.read_text().strip() == "--version"


@pytest.mark.parametrize("body", [None, "echo broken >&2; exit 3"])
def test_agent_spawn_failures_are_process_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str | None
) -> None:
    _stub_agent(tmp_path, monkeypatch, body)
    result = _agent_spawn()
    assert (result.ok, result.failure) == (False, FailureClass.PROCESS_START)
    assert result.error


def test_agent_spawn_times_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_agent(tmp_path, monkeypatch, "sleep 5")
    monkeypatch.setattr("csp.workflow.status._SPAWN_TIMEOUT", 0.2)
    result = _agent_spawn()
    assert (result.ok, result.failure) == (False, FailureClass.PROCESS_START)


def test_agent_spawn_without_a_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from csp.providers.isolated_agent import runner

    def none_found(*args, **kwargs):
        raise RuntimeError("No supported agent host is running or installed.")

    monkeypatch.setattr(runner, "detect_host", none_found)
    result = _agent_spawn()
    assert (result.ok, result.failure) == (False, FailureClass.PROCESS_START)
    assert "No supported agent host" in (result.error or "")


def test_collect_access_combines_every_check(rpc_workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_agent(tmp_path, monkeypatch, "echo 1.0.0")
    report = collect_access(rpc_workspace)
    assert [c.name for c in report.checks] == ["workspace-write", "backend:file", "agent-spawn"]
    assert report.ok


def test_access_report_is_not_ok_when_any_check_fails() -> None:
    report = AccessReport(
        checks=[
            AccessCheck(name="a", ok=True),
            AccessCheck(name="b", ok=False, failure=FailureClass.NETWORK, error="down"),
        ]
    )
    assert not report.ok


@pytest.mark.parametrize("failing", [False, True])
def test_status_access_command(rpc_workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: bool) -> None:
    _stub_agent(tmp_path, monkeypatch, "exit 3" if failing else "echo 1.0.0")
    base = ["--workspace", str(rpc_workspace.root)]

    result = CliRunner().invoke(app, [*base, "--output", "json", "status", "access"])
    payload = json.loads(result.output)
    assert result.exit_code == (1 if failing else 0)
    assert payload["ok"] is (not failing)
    agent = next(c for c in payload["checks"] if c["name"] == "agent-spawn")
    assert agent["ok"] is (not failing)
    assert ("failure" in agent) is failing

    plain = CliRunner().invoke(app, [*base, "--output", "plain", "status", "access"])
    assert plain.exit_code == result.exit_code
    assert plain.output.splitlines()[0] == f"Access: {'failed' if failing else 'ok'}"
    assert ("failed (process_start)" in plain.output) is failing
