"""Status collection: typed structs and parallel data gathering."""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
import subprocess
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum
from typing import Any

from csp_sdk.client import MemoryIndexState
from csp_sdk.errors import MissingRequiredMethodError, TransportError, UnavailableError
from pydantic import BaseModel, Field, computed_field

from csp import __version__
from csp.formats.store import StoreRegistration
from csp.ops.backend_connection import connect_backends, serves_store
from csp.ops.results import ReportError, error_text
from csp.providers.isolated_agent import runner
from csp.workflow.health import HealthCheck, Severity, run_health_checks
from csp.workflow.mining import pending_sessions
from csp.workspace import Workspace

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Typed report structs
# ---------------------------------------------------------------------------


class DraftsInfo(BaseModel):
    """Draft crafts in the local draft store by lifecycle state."""

    total: int = 0
    active: int = 0
    deprecated: int = 0


class ServerStatus(BaseModel):
    """One registered backend's RPC connection result."""

    name: str
    schemes: list[str]
    error: ReportError | None = None


class StoreStatus(BaseModel):
    """Local store settings and a verified backend resolution result."""

    uri: str
    alias: str | None = None
    name: str | None = None
    server: str | None = None
    source: bool = False
    trusted: bool = False
    destination: bool = False
    default_destination: bool = False
    draft: bool = False
    audience_scope: str | None = None
    error: ReportError | None = None


class SessionsInfo(BaseModel):
    total: int = 0
    unprocessed: int = 0


class StatusReport(BaseModel):
    default_destination: str = ""
    version: str = "unknown"
    workspace_version: str = "unknown"
    workspace: str = "unknown"
    stores: list[StoreStatus] = Field(default_factory=list)
    servers: list[ServerStatus] = Field(default_factory=list)
    drafts: DraftsInfo = Field(default_factory=DraftsInfo)
    sessions: SessionsInfo = Field(default_factory=SessionsInfo)
    health: list[HealthCheck] = Field(default_factory=list)
    errors: dict[str, ReportError] = Field(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def healthy(self) -> bool:
        """Whether every required collection and health check succeeded."""
        return not (
            self.errors
            or any(c.severity == Severity.error for c in self.health)
            or any(s.error is not None for s in self.servers)
            or any(s.error is not None for s in self.stores)
        )


class FailureClass(StrEnum):
    """Why a check is unavailable. ``other`` is a failure that is not an environment limit, such as a full disk."""

    NETWORK = "network"
    PERMISSION = "permission"
    READ_ONLY_FS = "read_only_fs"
    PROCESS_START = "process_start"
    OTHER = "other"


class AccessCheck(BaseModel):
    """One thing CSP needs to do, and the reason it cannot when ``ok`` is false."""

    name: str
    ok: bool
    failure: FailureClass | None = None
    error: str | None = None


class AccessReport(BaseModel):
    checks: list[AccessCheck] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ok(self) -> bool:
        """Whether every check is available."""
        return all(c.ok for c in self.checks)


# ---------------------------------------------------------------------------
# Data collection
# ---------------------------------------------------------------------------


def _fetch_workspace_version(ws: Workspace) -> str:
    return ws.version_fs_provider().read()


def _fetch_drafts(ws: Workspace) -> DraftsInfo:
    entries = [json.loads(entry.raw) for entry in ws.draft_store_fs_provider().catalog()]
    deprecated = sum(1 for data in entries if data.get("deprecated"))
    return DraftsInfo(total=len(entries), active=len(entries) - deprecated, deprecated=deprecated)


def _fetch_servers_and_stores(ws: Workspace) -> tuple[list[ServerStatus], list[StoreStatus]]:
    registrations = list(ws.vault.stores_fs_provider().registrations())
    draft_uri = ws.draft_store_fs_provider().uri()
    if not any(s.uri == draft_uri for s in registrations):
        registrations.append(StoreRegistration(draft_uri))
    entries = ws.rpc_servers(drafts=True)
    servers = [ServerStatus(name=name, schemes=list(entry.schemes)) for name, entry in entries.items()]
    stores = [
        StoreStatus(
            uri=str(s.uri),
            alias=s.alias,
            source=s.source,
            trusted=s.trusted,
            destination=s.destination,
            default_destination=s.default_destination,
            draft=s.uri == draft_uri,
        )
        for s in registrations
    ]
    for store, registration in zip(stores, registrations, strict=True):
        candidates = [name for name, entry in entries.items() if serves_store(name, entry, registration.uri)]
        if len(candidates) == 1:
            store.server = candidates[0]
        else:
            store.error = ValueError(
                f"expected one backend for scheme {registration.uri.scheme!r}; configure servers.yml"
            )

    store_users = ws.identity.store_users(*(registration.uri for registration in registrations))

    def check(server: ServerStatus) -> None:
        entry = entries[server.name]
        assigned = [(s, r) for s, r in zip(stores, registrations, strict=True) if s.server == server.name]
        try:
            with connect_backends(
                {server.name: entry},
                MemoryIndexState(),
                stores=tuple(registration.uri for _, registration in assigned) or None,
                store_users=store_users,
            ) as client:
                if client.store_resolver is None:
                    raise MissingRequiredMethodError("server does not advertise stores/resolve")
                for store, registration in assigned:
                    try:
                        resolved = client.store_resolver.resolve(registration.uri)
                        store.name = json.loads(resolved.store_metadata)["name"]
                        store.audience_scope = (
                            None if resolved.store_audience is None else resolved.store_audience.scope
                        )
                    except Exception as exc:  # noqa: BLE001
                        store.error = exc
        except Exception as exc:  # noqa: BLE001
            server.error = exc
            for store, _ in assigned:
                store.error = exc

    with ThreadPoolExecutor(max_workers=min(len(servers), 8)) as pool:
        list(pool.map(check, servers))
    return servers, stores


def _fetch_sessions(ws: Workspace) -> SessionsInfo:
    try:
        sessions = ws.host_sessions_fs_provider()
        pending = pending_sessions(sessions, ws.mining_fs_provider())
        return SessionsInfo(total=len(sessions.discover()), unprocessed=len(pending))
    except OSError:
        return SessionsInfo()


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------


def collect_status(ws: Workspace, *, plugin: bool = False) -> StatusReport:
    """Collect all status data into a typed ``StatusReport``."""
    errors: dict[str, Exception] = {}

    def run(name: str, fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001
            errors[name] = exc
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        fut_workspace_version = pool.submit(run, "workspace_version", _fetch_workspace_version, ws)
        fut_backends = pool.submit(run, "backends", _fetch_servers_and_stores, ws)
        fut_drafts = pool.submit(run, "drafts", _fetch_drafts, ws)
        fut_sessions = pool.submit(run, "sessions", _fetch_sessions, ws)
        fut_health = pool.submit(run, "health", lambda: run_health_checks(ws, network=False, plugin=plugin))

        workspace_version = fut_workspace_version.result() or "unknown"
        servers_list, stores_list = fut_backends.result() or ([], [])
        drafts = fut_drafts.result() or DraftsInfo()
        sessions = fut_sessions.result() or SessionsInfo()
        health = fut_health.result() or []

    return StatusReport(
        default_destination=next((s.uri for s in stores_list if s.default_destination), ""),
        version=__version__,
        workspace_version=workspace_version,
        workspace=str(ws.root),
        stores=stores_list,
        servers=servers_list,
        drafts=drafts,
        sessions=sessions,
        health=health,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# Access checks
# ---------------------------------------------------------------------------

_SPAWN_TIMEOUT = 10.0


def _pass(name: str) -> AccessCheck:
    return AccessCheck(name=name, ok=True)


def _fail(name: str, failure: FailureClass, error: str) -> AccessCheck:
    return AccessCheck(name=name, ok=False, failure=failure, error=error)


def _os_failure(exc: OSError) -> FailureClass:
    if exc.errno == errno.EROFS:
        return FailureClass.READ_ONLY_FS
    if exc.errno in (errno.EACCES, errno.EPERM):
        return FailureClass.PERMISSION
    return FailureClass.OTHER


def _backend_failure(error: BaseException) -> FailureClass | None:
    """Classify a backend error that stops CSP from using the backend, or None when the backend answered."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, TransportError):
            return FailureClass.PROCESS_START
        if isinstance(current, (UnavailableError, ConnectionError, TimeoutError, socket.gaierror)):
            return FailureClass.NETWORK
        if isinstance(current, OSError) and (failure := _os_failure(current)) is not FailureClass.OTHER:
            return failure
        current = current.__cause__ or current.__context__
    return None


def _workspace_write(ws: Workspace) -> AccessCheck:
    try:
        fd, path = tempfile.mkstemp(dir=ws.root, prefix=".access-")
        os.close(fd)
        os.unlink(path)
    except OSError as exc:
        return _fail("workspace-write", _os_failure(exc), str(exc))
    return _pass("workspace-write")


def _backend_access(ws: Workspace) -> list[AccessCheck]:
    try:
        servers, stores = _fetch_servers_and_stores(ws)
    except Exception as exc:  # noqa: BLE001
        return [_fail("backends", _backend_failure(exc) or FailureClass.OTHER, error_text(exc))]
    results = []
    for server in servers:
        name = f"backend:{server.name}"
        if server.error is not None:
            results.append(_fail(name, _backend_failure(server.error) or FailureClass.OTHER, error_text(server.error)))
            continue
        blocked = next(
            (
                (store.error, failure)
                for store in stores
                if store.server == server.name
                and store.error is not None
                and (failure := _backend_failure(store.error)) is not None
            ),
            None,
        )
        results.append(_pass(name) if blocked is None else _fail(name, blocked[1], error_text(blocked[0])))
    for store in stores:
        if store.server is None and store.error is not None:
            failure = _backend_failure(store.error) or FailureClass.OTHER
            results.append(_fail(f"store:{store.alias or store.uri}", failure, error_text(store.error)))
    return results


def _agent_spawn() -> AccessCheck:
    try:
        binary = runner._host_binary(runner.detect_host())
        done = subprocess.run(  # noqa: S603  # The binary is a supported agent host resolved from a fixed table.
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=_SPAWN_TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return _fail("agent-spawn", FailureClass.PROCESS_START, str(exc))
    if done.returncode != 0:
        detail = done.stderr.strip() or done.stdout.strip()
        return _fail(
            "agent-spawn", FailureClass.PROCESS_START, f"{binary} --version exited {done.returncode}: {detail}"
        )
    return _pass("agent-spawn")


def collect_access(ws: Workspace) -> AccessReport:
    """Probe what CSP needs from its environment: a writable workspace, reachable backends and a startable agent."""
    return AccessReport(checks=[_workspace_write(ws), *_backend_access(ws), _agent_spawn()])
