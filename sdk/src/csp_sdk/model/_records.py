"""Schemas for mutable publication records and immutable manifests."""

import re
import unicodedata
from typing import Annotated, Self

from pydantic import Field, model_validator

from csp_sdk.model._metadata import (
    CraftId,
    CraftUriText,
    DateTime,
    Digest,
    PinnedCraftUriText,
    Schema,
    Versioned,
    checked,
    unique,
)
from csp_sdk.model.documents import MAX_FILE_BYTES
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import DIGEST, UserUri

MAX_PATH_BYTES = 1024
MAX_SEGMENT_BYTES = 255
_END = r"(?![\s\S])"
_DEVICE = (
    r"(?:[Cc][Oo][Nn]|[Pp][Rr][Nn]|[Aa][Uu][Xx]|[Nn][Uu][Ll]|"
    r"[Cc][Oo][Mm][1-9¹²³]|[Ll][Pp][Tt][1-9¹²³])"
)
_CHAR = (
    r'[^/\\<>:"|?*\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e'
    r"\u2060\u2066-\u2069\ud800-\udfff\ufeff]"
)
_SEGMENT = rf"(?!\.)(?!{_DEVICE} *(?:\.|/|{_END}))(?![^/]*[. ](?:/|{_END})){_CHAR}{{1,255}}"
FILE_PATH = rf"^{_SEGMENT}(?:/{_SEGMENT})*{_END}"


def file_path(value: str) -> str:
    """Validate one relative file path without normalizing it."""
    if (
        not isinstance(value, str)
        or re.fullmatch(FILE_PATH, value) is None
        or not unicodedata.is_normalized("NFC", value)
        or len(value.encode("utf-8")) > MAX_PATH_BYTES
        or any(len(part.encode("utf-8")) > MAX_SEGMENT_BYTES for part in value.split("/"))
    ):
        raise InvalidDataError(str(value), "unsafe bundle-relative path")
    return value


FilePath = Annotated[
    str, checked(file_path), Field(json_schema_extra={"pattern": FILE_PATH, "maxLength": MAX_PATH_BYTES})
]


LifecycleReason = Annotated[str, Field(min_length=1, max_length=2048)]


class LifecycleSchema(Schema):
    at: DateTime
    by: UserUri
    reason: LifecycleReason
    replaced_by: (
        Annotated[list[CraftUriText], Field(min_length=1, json_schema_extra={"uniqueItems": True}), checked(unique)]
        | None
    ) = Field(default=None, alias="replaced_by")


class DeletionSchema(Schema):
    at: DateTime
    by: UserUri
    reason: LifecycleReason | None = None


class RevisionPublicationSchema(Schema):
    published_at: DateTime = Field(alias="published_at")
    by: UserUri
    source: PinnedCraftUriText | None = None
    revoked: LifecycleSchema | None = None
    deleted: DeletionSchema | None = None

    @model_validator(mode="after")
    def lifecycle(self) -> Self:
        if self.deleted is not None and self.revoked is not None:
            raise ValueError("a deleted revision cannot also be revoked")
        return self


class IndexSchema(Versioned):
    id: CraftId
    default_revision_digest: Digest = Field(alias="default_revision_digest")
    updated_at: DateTime = Field(alias="updated_at")
    deprecated: LifecycleSchema | None = None
    revisions: dict[Digest, RevisionPublicationSchema] = Field(
        json_schema_extra={"minProperties": 1, "propertyNames": {"pattern": rf"^{DIGEST}(?![\s\S])"}}
    )

    @model_validator(mode="after")
    def selections(self) -> Self:
        if self.default_revision_digest not in self.revisions:
            raise ValueError("invalid default revision")
        if self.revisions[self.default_revision_digest].deleted is not None:
            raise ValueError("the default revision cannot be deleted")
        return self


class TombstoneSchema(Versioned):
    id: CraftId
    updated_at: DateTime = Field(alias="updated_at")
    deleted: DeletionSchema

    @model_validator(mode="after")
    def committed(self) -> Self:
        if self.deleted.at != self.updated_at:
            raise ValueError("deletion time must equal updated_at")
        return self


class CraftDocumentRecordSchema(Schema):
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    size: Annotated[int, Field(ge=0, le=MAX_FILE_BYTES)]


class FileSchema(CraftDocumentRecordSchema):
    media_type: Annotated[
        str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}$")
    ] = Field(alias="media_type")
    executable: bool


class ManifestSchema(Versioned):
    craft_document: CraftDocumentRecordSchema
    assets: dict[str, FileSchema] = Field(
        default_factory=dict,
        min_length=1,
        json_schema_extra={
            "minProperties": 1,
            "propertyNames": {"allOf": [{"pattern": FILE_PATH}, {"pattern": r"^[^/]+/.+"}]},
        },
    )
