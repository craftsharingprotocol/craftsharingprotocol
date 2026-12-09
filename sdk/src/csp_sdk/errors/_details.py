"""Bounded public error context, independent of transport or exception types."""

import math
import re
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, ValidationInfo

Value = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Scalar = bool | int | str
MAX_METADATA = 8
MAX_RETRY_AFTER = 86400
_METADATA_KEY = re.compile(r"[a-z][A-Za-z0-9]{0,31}")
_METADATA_TEXT = re.compile(r"[A-Za-z0-9._:/+@-]{0,128}")
_PATH = re.compile(r"[^\x00-\x1f\x7f]{1,1024}")
_POINTER = re.compile(r"/?([A-Za-z0-9_-]{1,64})(?:/.*)?", re.DOTALL)
_PARAMETER = r"^/[A-Za-z0-9_-]{1,64}(?:/(?:[A-Za-z_][A-Za-z0-9_-]{0,63}|0|[1-9][0-9]{0,15})){0,7}$"
# Peer values are validated as sent; only authored values are repaired.
_PEER = {"peer": True}


def _peer(info: ValidationInfo) -> bool:
    return bool(info.context and info.context.get("peer"))


def _bounded(metadata: object) -> object:
    """Drop unsafe entries so a diagnostic value can never fail the error that carries it."""
    if not isinstance(metadata, dict):
        return None
    kept = {
        key: value
        for key, value in metadata.items()
        if isinstance(key, str)
        and _METADATA_KEY.fullmatch(key)
        and isinstance(value, (bool, int, str))
        and (not isinstance(value, str) or _METADATA_TEXT.fullmatch(value))
    }
    return dict(list(kept.items())[:MAX_METADATA]) or None


def _delay(value: object, info: ValidationInfo) -> object:
    """Round and clamp an authored delay into the contract's range so it can never fail its error."""
    if _peer(info):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return min(max(math.ceil(value), 1), MAX_RETRY_AFTER)


def _pointer(value: object, info: ValidationInfo) -> object:
    """Keep supported pointers and reduce other authored paths to a top-level name."""
    if _peer(info) or (isinstance(value, str) and re.fullmatch(_PARAMETER, value)):
        return value
    match = _POINTER.fullmatch(value) if isinstance(value, str) else None
    return f"/{match[1]}" if match else None


def _path(value: object, info: ValidationInfo) -> object:
    """Drop an authored path the contract cannot carry, so the resource kind still reaches the client."""
    if _peer(info) or not isinstance(value, str):
        return value
    return value if _PATH.fullmatch(value) else None


def _lowercase(value: object, info: ValidationInfo) -> object:
    return value if _peer(info) or not isinstance(value, str) else value.lower()


class Resource(BaseModel):
    """The resource whose lookup or validation failed."""

    model_config = ConfigDict(frozen=True)
    kind: Value
    path: Annotated[str | None, Field(pattern=r"^[^\x00-\x1f\x7f]{1,1024}$"), BeforeValidator(_path)] = None


class BackendDetail(BaseModel):
    """Backend-defined context for display and debugging. Portable clients never branch on it."""

    model_config = ConfigDict(frozen=True)
    namespace: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$"), BeforeValidator(_lowercase)]
    reason: Value
    metadata: Annotated[dict[str, Scalar] | None, BeforeValidator(_bounded)] = None


class ErrorDetails(BaseModel):
    """Public facts about a failure."""

    model_config = ConfigDict(populate_by_name=True, validate_assignment=True)
    reason: Value | None = None
    resource: Resource | None = None
    parameter: Annotated[str | None, Field(pattern=_PARAMETER), BeforeValidator(_pointer)] = None
    retry_after: Annotated[int | None, Field(ge=1, le=MAX_RETRY_AFTER, strict=True), BeforeValidator(_delay)] = Field(
        default=None, alias="retry_after"
    )
    default_revision_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    diagnostic_id: str | None = Field(default=None, alias="diagnostic_id", pattern=r"^[0-9a-f]{32}$")
    backend: BackendDetail | None = None

    def public(self) -> dict:
        """Serialize the bounded wire representation."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)

    @classmethod
    def decode(cls, data: object) -> "ErrorDetails":
        """Keep each valid field from a peer and drop the rest, so one bad field never hides the error."""
        if not isinstance(data, dict):
            return cls()
        kept = {}
        for name, field in cls.model_fields.items():
            key = field.alias or name
            if key not in data:
                continue
            try:
                cls.model_validate({key: data[key]}, context=_PEER)
            except ValidationError:
                continue
            kept[key] = data[key]
        return cls.model_validate(kept, context=_PEER)
