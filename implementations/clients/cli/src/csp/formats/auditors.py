"""Workspace auditor registry and the auditor request and response protocol."""

from __future__ import annotations

import posixpath
import re
from typing import Annotated, Literal

from csp_sdk.model.documents import MAX_FILE_BYTES, load
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import StoreUri
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from csp.formats.craft_state import AuditedFile
from csp.formats.sharing import SharingConditions

AUDITORS_FILE = "auditors.yml"
# A local audit guards the reader. A publication audit guards the readers of its destinations.
AuditContext = Literal["local", "publication"]
AUDIT_CONTEXTS: tuple[AuditContext, ...] = ("local", "publication")
DEFAULT_TIMEOUT = 500.0
MAX_RESPONSE_BYTES = 1_048_576

_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_RELATIVE_PATH_PATTERN = r"^(?!/)(?!.*\\)(?!.*(?:^|/)\.{1,2}(?:/|$))[^/\u0000]+(?:/[^/\u0000]+)*$"
_STRICT = ConfigDict(strict=True, extra="forbid", frozen=True)


def _auditor_id(value: str) -> str:
    if not _ID.fullmatch(value):
        raise ValueError(f"auditor id {value!r} must match ^[a-z][a-z0-9_-]{{0,63}}$")
    return value


def _integer(value: object) -> object:
    if type(value) is not int:
        raise ValueError("schema_version must be an integer")
    return value


def _named_keys(schema: dict) -> None:
    pattern, value = schema.pop("patternProperties").popitem()
    schema["propertyNames"] = {"pattern": pattern}
    schema["additionalProperties"] = value


def _store_uris(destinations: dict[str, SharingConditions]) -> dict[str, SharingConditions]:
    for uri in destinations:
        try:
            StoreUri(uri)
        except CspError:
            raise ValueError(f"destination {uri!r} is not a StoreUri") from None
    return destinations


Destinations = Annotated[dict[str, SharingConditions], AfterValidator(_store_uris)]


def _relative_path(value: str) -> str:
    parts = value.split("/")
    if (
        not value
        or "\\" in value
        or "\x00" in value
        or posixpath.isabs(value)
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"{value!r} is not a safe relative path")
    return value


AuditorId = Annotated[
    str,
    AfterValidator(_auditor_id),
    WithJsonSchema({"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,63}$"}),
]
SchemaVersion = Annotated[Literal[1], BeforeValidator(_integer)]
RelativePath = Annotated[
    str,
    AfterValidator(_relative_path),
    WithJsonSchema({"type": "string", "pattern": _RELATIVE_PATH_PATTERN}),
]


class AuditorRegistration(BaseModel):
    """One auditor command run against every audited craft."""

    model_config = _STRICT

    command: list[str] = Field(
        min_length=1,
        json_schema_extra={"prefixItems": [{"type": "string", "minLength": 1}]},
        description="Argv executed without a shell from the registry directory. Relative paths resolve "
        "against that directory and bare names against PATH.",
    )
    version: str = Field(
        min_length=1,
        description="Implementation version. Change it whenever the code, prompts, dependencies, or policy change.",
    )
    timeout: float = Field(
        default=DEFAULT_TIMEOUT,
        gt=0,
        allow_inf_nan=False,
        description="Maximum elapsed seconds for one invocation.",
    )

    @field_validator("command")
    @classmethod
    def _valid_command(cls, command: list[str]) -> list[str]:
        if not command[0]:
            raise ValueError("the executable must be a nonempty string")
        if any("\x00" in arg for arg in command):
            raise ValueError("command arguments must not contain NUL characters")
        return command


class AuditorRegistry(BaseModel):
    """Model for auditors.yml, the complete audit pipeline. Every auditor must clear a craft."""

    model_config = _STRICT

    schema_version: SchemaVersion = Field(description="auditors.yml format version.")
    auditors: dict[AuditorId, AuditorRegistration] = Field(
        min_length=1, json_schema_extra=_named_keys, description="Registered auditors, keyed by a caller-chosen id."
    )


class AuditorRequest(BaseModel):
    """Document sent to an auditor on stdin."""

    model_config = _STRICT

    schema_version: SchemaVersion = Field(description="Auditor protocol version.")
    craft_path: str = Field(min_length=1, description="Absolute path to the CSP-owned staged craft.")
    revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$", description="Digest of the audited revision.")
    files: dict[RelativePath, AuditedFile] = Field(
        min_length=1, json_schema_extra=_named_keys, description="Exact inspected selection, including the manifest."
    )
    destinations: Destinations = Field(
        description="Stores the craft is being prepared for publication to, keyed by store URI, with the "
        "conditions each reported. Empty when the craft is audited for local use."
    )

    @field_validator("craft_path")
    @classmethod
    def _absolute(cls, path: str) -> str:
        if "\x00" in path or not posixpath.isabs(path):
            raise ValueError("craft_path must be an absolute path")
        return path


class AuditorFinding(BaseModel):
    """One finding reported by an auditor."""

    model_config = _STRICT

    file: RelativePath = Field(description="Inspected file the finding concerns, relative to the craft.")
    severity: Literal["warning", "critical"] = Field(description="A critical finding blocks clearance.")
    category: str = Field(min_length=1, description="Kind of risk, such as a secret or company policy.")
    description: str = Field(min_length=1, description="What the auditor found and why it matters.")


class AuditorResponse(BaseModel):
    """Document a completed auditor writes to stdout."""

    model_config = _STRICT

    schema_version: SchemaVersion = Field(description="Auditor protocol version.")
    cleared: bool = Field(description="Whether this auditor clears the craft.")
    findings: list[AuditorFinding] = Field(description="What this auditor flagged.")
    message: str = Field(description="Summary of the assessment or the reason it blocked.")


class AuditorResult(BaseModel):
    """One auditor's completed assessment, attributed by CSP."""

    model_config = _STRICT

    auditor: AuditorId = Field(description="Registered id of the auditor.")
    version: str = Field(min_length=1, description="Registered version when it ran.")
    cleared: bool = Field(description="Whether this auditor cleared the craft.")
    findings: list[AuditorFinding] = Field(description="What this auditor flagged.")
    message: str = Field(description="Summary of the assessment or the reason it blocked.")

    @property
    def blocks(self) -> bool:
        return not self.cleared or any(finding.severity == "critical" for finding in self.findings)


class PipelineAuditRecord(BaseModel):
    """Local record of one complete pipeline run over a revision."""

    model_config = _STRICT

    schema_version: SchemaVersion = Field(description="Audit record format version.")
    audited_files: dict[RelativePath, AuditedFile] = Field(
        min_length=1, json_schema_extra=_named_keys, description="Every file present during the inspection."
    )
    auditors: list[AuditorResult] = Field(
        min_length=1, description="Each auditor's result, in name order. All must clear the craft."
    )
    destinations: Destinations = Field(
        description="Stores the audited working copy was prepared for, keyed by store URI. "
        "The verdict clears publication only to these stores, while their conditions are unchanged."
    )

    @field_validator("auditors")
    @classmethod
    def _sorted_unique(cls, auditors: list[AuditorResult]) -> list[AuditorResult]:
        names = [result.auditor for result in auditors]
        if names != sorted(set(names)):
            raise ValueError("auditors must be unique and in name order")
        return auditors

    @model_validator(mode="after")
    def _findings_name_audited_files(self) -> PipelineAuditRecord:
        for result in self.auditors:
            for finding in result.findings:
                if finding.file not in self.audited_files:
                    raise ValueError(f"finding names unaudited file {finding.file!r}")
        return self

    @property
    def cleared(self) -> bool:
        return not any(result.blocks for result in self.auditors)


def parse_registry(raw: bytes) -> AuditorRegistry:
    """Parse auditors.yml strictly."""
    try:
        return AuditorRegistry.model_validate(load(raw, AUDITORS_FILE, yaml_document=True))
    except ValidationError as exc:
        raise InvalidDataError(AUDITORS_FILE, str(exc), code="invalid_document") from exc


def parse_response(raw: bytes, request: AuditorRequest) -> AuditorResponse:
    """Parse one auditor response and require every finding to name an inspected file."""
    try:
        response = AuditorResponse.model_validate(load(raw, "auditor response", limit=MAX_RESPONSE_BYTES))
    except ValidationError as exc:
        raise InvalidDataError("auditor response", str(exc), code="invalid_document") from exc
    for finding in response.findings:
        if finding.file not in request.files:
            raise InvalidDataError("auditor response", f"finding names uninspected file {finding.file!r}")
    return response


def parse_audit_record(raw: bytes, path: str) -> PipelineAuditRecord:
    """Parse a stored audit record strictly."""
    try:
        return PipelineAuditRecord.model_validate(load(raw, path, yaml_document=True, limit=MAX_FILE_BYTES))
    except ValidationError as exc:
        raise InvalidDataError(path, str(exc), code="invalid_document") from exc
