"""Packaged default auditor: CSP's content checks and isolated security analysis.

Run as ``python -m csp.workflow.security_auditor``. It reads one auditor request on
stdin and writes one auditor response on stdout. Failures go to stderr with exit 1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import BinaryIO, TextIO

from pydantic import BaseModel, Field, ValidationError

from csp.formats.auditors import AuditorFinding, AuditorRegistry, AuditorRequest, AuditorResponse
from csp.formats.craft_state import AuditFinding, StageAuditOutput
from csp.formats.sharing import SharingConditions
from csp.workflow.isolated_agent import run_isolated
from csp.workflow.redaction import SECRET_CATEGORIES, Redactor, restorable
from csp.workspace.providers.craft_submission_fs import CraftFileEntry, iter_craft_files

DEFAULT_AUDITOR = "security"
# The isolated agent runner reads this before detecting a host itself.
HOST_ENV = "CSP_AGENT_HOST"
MAX_CONTENT_CHARS = 100_000


_TEXT_EXTENSIONS = frozenset(
    {
        ".md",
        ".txt",
        ".sh",
        ".bash",
        ".zsh",
        ".py",
        ".js",
        ".ts",
        ".yml",
        ".yaml",
        ".json",
        ".toml",
        ".cfg",
        ".ini",
        ".csv",
    }
)


def _is_binary(data: bytes) -> bool:
    """Return True if *data* looks like binary content.

    Uses a byte-proportion heuristic: if more than 30% of the first 8 KB
    are non-text bytes (control characters outside the normal ASCII range),
    treat the content as binary. This handles UTF-16 files without BOM and
    avoids false positives on files that contain a single null byte.
    """
    sample = data[:8192]
    if not sample:
        return False
    non_text = sum(1 for b in sample if b < 9 or (14 <= b < 32) or b == 127)
    return non_text / len(sample) > 0.30


def _finding(rel: str, severity: str, category: str, description: str) -> AuditFinding:
    return AuditFinding(file=rel, severity=severity, category=category, description=description)


class AuditCollectResult(BaseModel):
    """Craft content and warnings collected for the audit agent."""

    content: str
    warnings: list[AuditFinding] = Field(default_factory=list)
    redacted: dict[str, dict[str, int]] = Field(default_factory=dict, exclude=True)


def collect(files: Iterable[CraftFileEntry], redactor: Redactor | None = None) -> AuditCollectResult:
    """Collect content and warnings from a craft's files.

    With *redactor*, each file's text is redacted before it joins the content, and
    ``redacted`` counts the values redacted in each file by category.
    """
    parts: list[str] = []
    warnings: list[AuditFinding] = []
    redacted: dict[str, dict[str, int]] = {}
    total_chars = 0
    truncated = False

    for rel, raw, error in files:
        if error == "path-traversal":
            warnings.append(_finding(rel, "critical", "path-traversal", f"Symlink escapes craft root: {rel}"))
            continue
        if error == "unreadable":
            warnings.append(
                _finding(
                    rel,
                    "warning",
                    "unreadable-file",
                    f"File could not be read (permission denied or OS error) — excluded from scan: {rel}",
                )
            )
            continue

        assert raw is not None
        if _is_binary(raw):
            rel_lower = rel.lower()
            is_suspect = any(rel_lower.endswith(ext) for ext in _TEXT_EXTENSIONS)
            warnings.append(
                _finding(
                    rel,
                    "critical" if is_suspect else "warning",
                    "obfuscated-payload" if is_suspect else "binary-file",
                    f"Binary content in text file: {rel} (possible obfuscated payload)"
                    if is_suspect
                    else f"Binary file detected: {rel}",
                )
            )
            continue

        if truncated:
            continue

        text = raw.decode("utf-8", errors="replace")
        if redactor is not None:
            text = redactor.redact(text)
            if counts := redactor.count_redactions(text):
                redacted[rel] = counts
        part = f"--- file: {rel} ---\n{text}\n"
        if total_chars + len(part) > MAX_CONTENT_CHARS:
            remaining = MAX_CONTENT_CHARS - total_chars
            if remaining > 0:
                parts.append(part[:remaining])
            warnings.append(
                _finding(
                    rel,
                    "critical",
                    "oversized-content",
                    f"Content truncated at {MAX_CONTENT_CHARS} chars. "
                    f"File '{rel}' and any subsequent files were not scanned. "
                    f"Audit result must be BLOCKED until the craft is reduced in size.",
                )
            )
            truncated = True
            continue

        parts.append(part)
        total_chars += len(part)

    return AuditCollectResult(content="".join(parts), warnings=warnings, redacted=redacted)


def collect_at(craft_path: Path) -> AuditCollectResult:
    """Collect the redacted content and warnings for the craft directory at *craft_path*."""
    return collect(iter_craft_files(craft_path), Redactor())


_SECRETS = SECRET_CATEGORIES - {"user"}
_REDACTED_LABELS = {
    "key": "private key",
    "token": "service token",
    "credential": "credential",
    "user": "home-folder username",
    "email": "email address",
    "host": "private hostname",
    "ip": "private IP address",
}


def _redaction_findings(
    redacted: Mapping[str, Mapping[str, int]], destinations: Mapping[str, SharingConditions]
) -> list[AuditFinding]:
    """Report the values the audit agent never saw, since only the CLI can judge them.

    A secret blocks any publication and is a warning for local use. Any other value blocks
    publication to each store whose audience may not see it, and is not checked for local use.
    """
    scopes = {
        store: conditions.store_audience.scope if conditions.store_audience else None
        for store, conditions in sorted(destinations.items())
    }
    findings: list[AuditFinding] = []
    for rel, counts in redacted.items():
        for category, count in sorted(counts.items()):
            note = (
                f"The local scan redacted {count} {_REDACTED_LABELS[category]} occurrence(s) "
                "before the audit agent saw them"
            )
            if category in _SECRETS:
                severity = "critical" if destinations else "warning"
                findings.append(_finding(rel, severity, "secret", f"{note}. Remove it from the craft."))
                continue
            exposed = [
                f"{store} ({scope or 'unknown'})"
                for store, scope in scopes.items()
                if category not in restorable([scope])
            ]
            if exposed:
                description = f"{note}. Its audience may not see it: {', '.join(exposed)}."
                findings.append(_finding(rel, "critical", "audience-exposure", description))
    return findings


class AuditAgentResponse(StageAuditOutput):
    """The isolated audit agent's final reply: its verdict, or an infrastructure error."""

    error: str | None = None


AuditAgentRunner = Callable[[Path], AuditAgentResponse]


class AuditDestination(BaseModel):
    """A store the craft is about to be published to, as the audit agent sees it."""

    store: str
    scope: str | None


def run_audit_agent(
    craft_path: Path,
    collected: AuditCollectResult | None = None,
    *,
    destinations: Mapping[str, SharingConditions] | None = None,
) -> AuditAgentResponse:
    """Invoke the installed isolated audit agent and parse the verdict it returns.

    The agent has no tools. It reads the collected content and destinations in its prompt and writes nothing.
    The content is redacted, so the secret and private values the CLI matches never reach the model provider.
    """
    collected = collected or collect_at(craft_path)
    targets = [
        AuditDestination(store=store, scope=conditions.store_audience.scope if conditions.store_audience else None)
        for store, conditions in sorted((destinations or {}).items())
    ]
    result = run_isolated(
        "audit",
        add_dirs=[str(craft_path)],
        prompt=(
            f"craft_path: {craft_path}\n"
            f"collected: {collected.model_dump_json(by_alias=True, exclude_none=True)}\n"
            f"destinations: {json.dumps([target.model_dump(by_alias=True) for target in targets])}"
        ),
    )

    try:
        response = AuditAgentResponse.model_validate(result)
    except ValidationError as exc:
        # Pydantic's own repr truncates a long input_value, which is exactly
        # the case that matters most here (a malformed response is usually
        # the agent's entire raw, possibly long, stdout). Show a real slice
        # of it directly rather than relying on that truncation.
        raw = str(result)[:2000]
        raise RuntimeError(f"invalid audit-agent response: {exc}\nraw result: {raw}") from exc
    return response


def _audit_verdict(
    craft_path: Path, run_agent: AuditAgentRunner | None, destinations: Mapping[str, SharingConditions]
) -> StageAuditOutput:
    static = collect_at(craft_path)
    response = run_agent(craft_path) if run_agent else run_audit_agent(craft_path, static, destinations=destinations)
    if response.error:
        raise RuntimeError(f"audit agent infrastructure failure: {response.error}")
    return _enforce_static_findings(response, [*static.warnings, *_redaction_findings(static.redacted, destinations)])


def _enforce_static_findings(agent: StageAuditOutput, findings: list[AuditFinding]) -> StageAuditOutput:
    """Merge trusted collector findings and block every critical result."""
    merged = list(agent.findings)
    seen = {(item.file, item.severity, item.category, item.description) for item in merged}
    for finding in findings:
        identity = (finding.file, finding.severity, finding.category, finding.description)
        if identity not in seen:
            merged.append(finding)
            seen.add(identity)
    critical = any(item.severity == "critical" for item in merged)
    message = agent.message
    if critical and not message:
        message = "Blocked by critical static audit findings"
    return StageAuditOutput(cleared=agent.cleared and not critical, findings=merged, message=message)


def default_registry() -> AuditorRegistry:
    """The registry ``csp init workspace`` seeds: this auditor, run by the current interpreter."""
    return AuditorRegistry(
        schema_version=1,
        auditors={
            DEFAULT_AUDITOR: {"command": [sys.executable, "-m", "csp.workflow.security_auditor"], "version": "1"}
        },
    )


def assess(request: AuditorRequest, run_agent: AuditAgentRunner | None = None) -> AuditorResponse:
    """Audit the staged craft named by *request*."""
    craft_path = Path(request.craft_path)
    if not craft_path.is_dir():
        raise RuntimeError(f"craft_path is not a directory: {craft_path}")
    return _response(_audit_verdict(craft_path, run_agent, request.destinations), request)


def _response(verdict: StageAuditOutput, request: AuditorRequest) -> AuditorResponse:
    """Express the agent verdict in the strict contract without losing a blocking finding."""
    findings: list[AuditorFinding] = []
    unplaced: list[AuditFinding] = []
    for finding in verdict.findings:
        path = _inspected_path(finding.file, request)
        if path is None or finding.severity not in ("warning", "critical") or not finding.category:
            unplaced.append(finding)
            continue
        findings.append(
            AuditorFinding(
                file=path,
                severity=finding.severity,
                category=finding.category,
                description=finding.description or finding.category,
            )
        )
    blocking = [finding for finding in unplaced if finding.severity != "warning"]
    message = "\n".join([verdict.message, *(f"{finding.file}: {finding.description}" for finding in unplaced)]).strip()
    return AuditorResponse(
        schema_version=1,
        cleared=verdict.cleared and not blocking,
        findings=findings,
        message=message,
    )


def _inspected_path(file: str, request: AuditorRequest) -> str | None:
    if file in request.files:
        return file
    prefix = request.craft_path.rstrip("/") + "/"
    relative = file.removeprefix(prefix)
    return relative if relative != file and relative in request.files else None


def main(
    stdin: BinaryIO,
    stdout: TextIO,
    stderr: TextIO,
    run_agent: AuditAgentRunner | None = None,
    argv: list[str] | None = None,
) -> int:
    """Run one assessment. ``--host`` pins the agent host instead of detecting it."""
    parser = argparse.ArgumentParser(prog="python -m csp.workflow.security_auditor")
    parser.add_argument("--host", help="Agent host for the isolated audit agent: claude, codex or devin.")
    try:
        args = parser.parse_args(argv or [])
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    if args.host:
        os.environ[HOST_ENV] = args.host
    try:
        request = AuditorRequest.model_validate_json(stdin.read())
        response = assess(request, run_agent)
    except (OSError, RuntimeError, ValueError, ValidationError) as exc:
        print(f"csp security auditor: {exc}", file=stderr)
        return 1
    stdout.write(response.model_dump_json(by_alias=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.stdin.buffer, sys.stdout, sys.stderr, argv=sys.argv[1:]))
