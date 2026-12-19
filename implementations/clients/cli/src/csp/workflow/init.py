"""CSP workspace and plugin initialization."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, computed_field

from csp import __version__
from csp.ops.backend_connection import connect_backends
from csp.ops.draft_store import create_draft_store, draft_metadata
from csp.ops.results import ReportError
from csp.workflow.config import reset_value, set_telemetry_enabled
from csp.workflow.health import HealthCheck, layout_message, old_layout_paths, run_workspace_checks
from csp.workflow.security_auditor import default_registry
from csp.workflow.telemetry import telemetry_notice_seen
from csp.workspace import Workspace
from csp.workspace.providers.claude_settings import ensure_workspace_permissions
from csp.workspace.vault import display_path


class InitStep(BaseModel):
    step: str
    status: str
    error: ReportError | None = None


class InitResult(BaseModel):
    success: bool
    steps: list[InitStep]


class InitCheckResult(BaseModel):
    findings: list[HealthCheck]

    @computed_field
    @property
    def ready(self) -> bool:
        return not self.findings


def check_workspace(ws: Workspace) -> InitCheckResult:
    """Inspect workspace readiness without changing local state."""
    return InitCheckResult(findings=run_workspace_checks(ws))


def check_plugin(ws: Workspace) -> InitCheckResult:
    """Inspect workspace and plugin readiness without changing local state."""
    from csp.workflow.health import run_plugin_checks

    return InitCheckResult(findings=[*run_workspace_checks(ws), *run_plugin_checks(ws)])


def run_workspace_init(ws: Workspace, draft_user_uri: str | None = None, telemetry: bool | None = None) -> InitResult:
    """Initialize the local workspace.

    *draft_user_uri* is the identity drafts are written as. Without it, a saved one is kept, and
    otherwise a local one is generated.

    *telemetry* is the user's choice after seeing the telemetry notice. Without it, a choice made
    against the current notice is kept, and otherwise telemetry is turned off.
    """
    if found := old_layout_paths(ws):
        return InitResult(
            success=False,
            steps=[InitStep(step="workspace-layout", status="error", error=ValueError(layout_message(ws, found)))],
        )
    steps: list[InitStep] = []

    def step(name: str, fn: Callable[[], object]) -> bool:
        try:
            fn()
            steps.append(InitStep(step=name, status="ok"))
            return True
        except Exception as exc:  # noqa: BLE001
            steps.append(InitStep(step=name, status="error", error=exc))
            return False

    def directories() -> None:
        ws.analytics_dir.mkdir(parents=True, exist_ok=True)

    def configs() -> None:
        ws.vault.stores_fs_provider().init()
        ws.config_fs_provider().init()

    def telemetry_consent() -> None:
        if telemetry is not None:
            set_telemetry_enabled(ws, enabled=telemetry, acknowledge=True)
        elif not telemetry_notice_seen(ws) and ws.config_fs_provider().load().telemetry.enabled:
            set_telemetry_enabled(ws, enabled=False)

    def auditors() -> None:
        provider = ws.auditors_fs_provider()
        provider.init(default_registry())
        provider.rebind(default_registry())

    def draft_identity() -> None:
        ws.identity.choose_draft(draft_user_uri)

    def draft_store() -> None:
        from csp_sdk.client import MemoryIndexState

        store = ws.draft_store_fs_provider().uri()
        name, entry = ws.draft_server()
        metadata = draft_metadata(store, str(ws.identity.draft()))
        with connect_backends({name: entry}, MemoryIndexState()) as client:
            create_draft_store(client, store, metadata)

    if error := ws.config_fs_provider().load_error():
        return InitResult(success=False, steps=[InitStep(step="configs", status="error", error=ValueError(error))])

    operations = [
        ("directories", directories),
        ("configs", configs),
        ("telemetry", telemetry_consent),
        ("auditors", auditors),
        ("draft-identity", draft_identity),
        ("draft-store", draft_store),
        ("version", lambda: ws.version_fs_provider().write(__version__)),
    ]
    for name, operation in operations:
        if not step(name, operation):
            return InitResult(success=False, steps=steps)
    return InitResult(success=True, steps=steps)


def run_plugin_init(ws: Workspace) -> InitResult:
    """Configure Claude permissions for an existing CSP workspace."""
    try:
        report = check_workspace(ws)
        if not report.ready:
            details = "; ".join(f"{finding.id}: {finding.message}" for finding in report.findings)
            raise ValueError(f"workspace setup is incomplete ({details}); run csp init workspace first")
    except (OSError, ValueError) as exc:
        return InitResult(success=False, steps=[InitStep(step="workspace-check", status="error", error=exc)])
    try:
        ensure_workspace_permissions(ws.claude_settings, display_path(ws.root))
        # Choosing the permissions replaces an earlier decline.
        if not ws.config_fs_provider().load().plugin.workspace_permissions.enabled:
            reset_value(ws, "plugin.workspace_permissions.enabled")
    except (OSError, ValueError) as exc:
        return InitResult(success=False, steps=[InitStep(step="workspace-permissions", status="error", error=exc)])
    return InitResult(success=True, steps=[InitStep(step="workspace-permissions", status="ok")])
