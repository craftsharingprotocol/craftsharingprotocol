"""Run the packaged security auditor in-process so tests can fake its isolated agent.

The security auditor still reads its request, enforces its contract, and writes its
response. Only the process boundary is skipped, so a test's patch of
``csp.workflow.security_auditor.run_audit_agent`` or ``_audit_verdict`` reaches it.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from csp_sdk.model.revision import VerifiedRevision

from csp.formats.auditors import AuditContext, AuditorFinding, AuditorResult, PipelineAuditRecord
from csp.formats.craft_state import AuditedFile
from csp.formats.sharing import SharingConditions
from csp.providers.protocols import AuditorExecutionError, AuditorRunner
from csp.workflow import audit, security_auditor
from csp.workflow.security_auditor import DEFAULT_AUDITOR, default_registry
from csp.workspace import Workspace
from csp.workspace.providers.craft_scratch_fs import Preparation


class InProcessAuditorRunner(AuditorRunner):
    """Call ``security_auditor.main`` directly for every registered command."""

    def run(self, command: list[str], *, cwd: Path, stdin: bytes, timeout: float) -> bytes:
        stdout, stderr = io.StringIO(), io.StringIO()
        status = security_auditor.main(io.BytesIO(stdin), stdout, stderr)
        if status != 0:
            raise AuditorExecutionError(f"exited with status {status}\n{stderr.getvalue()}")
        return stdout.getvalue().encode("utf-8")


def seed_registry(root: Path) -> None:
    """Give the workspace at *root* the registry ``csp init workspace`` writes, run by this interpreter."""
    Workspace(root=root).auditors_fs_provider().init(default_registry())


def use_in_process_auditors(monkeypatch: Any) -> None:
    """Run auditors in-process and give a workspace without a registry the default one.

    *monkeypatch* is a pytest ``MonkeyPatch``. Meant for an autouse fixture, so tests that
    predate the auditor registry keep auditing through the real pipeline.
    """
    load_config = audit.audit_config

    def seeded_config(ws: Workspace) -> audit.AuditConfig:
        ws.auditors_fs_provider().init(default_registry())
        return load_config(ws)

    monkeypatch.setattr(Workspace, "auditor_runner", lambda self: InProcessAuditorRunner())
    monkeypatch.setattr(audit, "audit_config", seeded_config)


def record_audit(
    root: Path,
    revision: VerifiedRevision,
    *,
    cleared: bool = True,
    message: str = "",
    findings: list[AuditorFinding] | None = None,
    audited_files: dict[str, AuditedFile] | None = None,
    destinations: dict[str, SharingConditions] | None = None,
    context: AuditContext,
) -> PipelineAuditRecord:
    """Record a security auditor verdict for *revision* in *context*, prepared for *destinations*.

    The record covers every file of the revision unless *audited_files* names a subset.
    """
    ws = Workspace(root=root)
    ws.auditors_fs_provider().init(default_registry())
    result = AuditorResult(
        auditor=DEFAULT_AUDITOR, version="1", cleared=cleared, findings=findings or [], message=message
    )
    record = PipelineAuditRecord(
        schema_version=1,
        audited_files=audited_files or {file.path: AuditedFile.from_file(file) for file in revision.files.files},
        auditors=[result],
        destinations=destinations or {},
    )
    ws.vault.craft_state_fs_provider().write_audit_record(
        revision.metadata.id, revision.digest.removeprefix("sha256:"), record, context=context
    )
    return record


def prepare_audited_copy(root: Path, revision: VerifiedRevision, destinations: dict[str, SharingConditions]) -> Path:
    """Stage *revision* as a working copy prepared for *destinations* and record a cleared audit of it there."""
    preparation = Preparation(destinations=destinations, revision=revision.digest)
    copy = (
        Workspace(root=root)
        .craft_scratch_fs_provider()
        .prepare(revision.metadata.id, revision.files.files, preparation)
    )
    record_audit(root, revision, destinations=destinations, context="publication")
    return copy.path
