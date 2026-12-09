"""Workspace audit verdicts."""

from hashlib import sha256

from csp_sdk.model.revision import File
from pydantic import BaseModel, ConfigDict, Field

PREFERENCES_FILE = "preferences.yml"


class AuditedFile(BaseModel):
    """Content hash and executable flag observed for a reviewed file."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    executable: bool

    @classmethod
    def from_file(cls, file: File) -> "AuditedFile":
        return cls(sha256=sha256(file.content).hexdigest(), executable=file.executable)


class AuditFinding(BaseModel):
    """A single finding from the audit agent."""

    model_config = ConfigDict(extra="allow")

    file: str = Field(description="Path of the offending file, relative to the craft directory")
    severity: str = Field(description="How serious the audit agent judged the finding to be")
    category: str = Field(description="Kind of risk found, such as a secret, PII, or prompt injection")
    description: str = Field(description="What the audit agent found and why it is a risk")


class StageAuditOutput(BaseModel):
    """The verdict the security auditor's isolated agent returns as its final reply."""

    cleared: bool = Field(description="Whether the audit passed. False blocks the craft from progressing.")
    findings: list[AuditFinding] = Field(
        default=[], description="What the audit agent flagged. Any critical finding blocks progression."
    )
    message: str = Field(
        default="", description="Summary of the verdict, or the reason it blocked. Empty if there is nothing to report."
    )
