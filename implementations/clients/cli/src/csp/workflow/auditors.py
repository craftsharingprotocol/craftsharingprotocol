"""Run the configured auditor pipeline and aggregate its results."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from csp_sdk.model.errors import InvalidDataError

from csp.formats.auditors import (
    AuditorRegistry,
    AuditorRequest,
    AuditorResult,
    PipelineAuditRecord,
    parse_response,
)
from csp.providers.protocols import AuditorExecutionError, AuditorRunner


@dataclass(frozen=True)
class PipelineVerdict:
    """Aggregate of every auditor's result, in run order."""

    results: tuple[AuditorResult, ...]

    @property
    def cleared(self) -> bool:
        return not any(result.blocks for result in self.results)

    def record(self, request: AuditorRequest) -> PipelineAuditRecord:
        """Bind this verdict to the inspected files and the stores they were audited for."""
        return PipelineAuditRecord(
            schema_version=1,
            audited_files=request.files,
            auditors=list(self.results),
            destinations=request.destinations,
        )


def run_pipeline(
    registry: AuditorRegistry,
    directory: Path,
    request: AuditorRequest,
    runner: AuditorRunner,
    check_integrity: Callable[[], None],
) -> PipelineVerdict:
    """Run every auditor in name order against the same staged selection.

    A completed block does not stop the pipeline. An execution failure or a change to
    the staged files does, and raises before any verdict exists.
    """
    stdin = request.model_dump_json(by_alias=True).encode("utf-8")
    results = []
    for name, registration in sorted(registry.auditors.items()):
        try:
            raw = runner.run(registration.command, cwd=directory, stdin=stdin, timeout=registration.timeout)
            response = parse_response(raw, request)
        except (AuditorExecutionError, InvalidDataError) as exc:
            raise AuditorExecutionError(f"auditor {name!r} failed: {exc}") from None
        check_integrity()
        results.append(
            AuditorResult(
                auditor=name,
                version=registration.version,
                cleared=response.cleared,
                findings=response.findings,
                message=response.message,
            )
        )
    return PipelineVerdict(tuple(results))
