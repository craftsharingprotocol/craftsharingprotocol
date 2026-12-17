"""Validation schemas. Business objects are constructed in model.py."""

import math
import re
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from typing import Annotated, Any, Literal, Self, TypeVar, cast
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from csp_sdk.model._file_uri import HOST
from csp_sdk.model.audience import Audience
from csp_sdk.model.errors import CspError, InvalidDataError
from csp_sdk.model.identity import (
    CRAFT_ID,
    CRAFT_URI,
    DIGEST,
    EXTENSION,
    MAX_EXTENSION_DOMAIN_LENGTH,
    MAX_EXTENSION_NAME_LENGTH,
    NAME,
    PINNED_CRAFT_URI,
    STORE_URI,
    UNPINNED_CRAFT_URI,
    CraftUri,
    StoreUri,
    UserUri,
    craft_id,
    extension,
    matches,
)
from csp_sdk.version import CSP_SPEC_VERSION

MAX_METADATA_BYTES = 65536
MAX_EXTENSION_VALUE_BYTES = 8192
MAX_EXTENSIONS_BYTES = 65536
MAX_TAG_LENGTH = 50
_TAG_EDGE = r"\x00-\x20\x7f-\x9f\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ud800-\udfff"
_TAG_INNER = r"\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff"
TAG_PATTERN = rf"^[^{_TAG_EDGE}](?:[^{_TAG_INNER}]*[^{_TAG_EDGE}])?(?![\s\S])"
DESCRIPTION_PATTERN = r"^[^\n\u000b\u000c\r\u001c-\u001e\u0085\u2028\u2029]+(?![\s\S])"
_SOURCE_USERINFO = r"(?:[A-Za-z0-9._~!$&'()*+,;=:-]|%[0-9A-Fa-f]{2})*"
_SOURCE_AUTHORITY = rf"(?:{_SOURCE_USERINFO}@)?{HOST}(?::[0-9]*)?"
SOURCE_URL = (
    r"[A-Za-z][A-Za-z0-9+.-]*:(?!//(?:[?#]|$))(?=[^?#])"
    rf"(?://{_SOURCE_AUTHORITY}"
    r"(?:/(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*)?"
    r"|(?!//)(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*)"
    r"(?:\?(?:[A-Za-z0-9._~!$&'()*+,;=:@/?-]|%[0-9A-Fa-f]{2})*)?"
    r"(?:#(?:[A-Za-z0-9._~!$&'()*+,;=:@/?-]|%[0-9A-Fa-f]{2})*)?"
)
FUNDING_URI = (
    r"https://(?:[A-Za-z0-9._~!$&'()*+,;=:\[\]-]|%[0-9A-Fa-f]{2})+"
    r"(?:/(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*)?"
    r"(?:\?(?:[A-Za-z0-9._~!$&'()*+,;=:@/?-]|%[0-9A-Fa-f]{2})*)?"
    r"(?:#(?:[A-Za-z0-9._~!$&'()*+,;=:@/?-]|%[0-9A-Fa-f]{2})*)?"
)

TIMESTAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9]\.[0-9]{3}Z"
BUILTIN_KINDS = ("insight", "failure", "procedure", "intention", "note")
_EXTENSION_VALUE = (
    rf"(?=[^/]{{1,{MAX_EXTENSION_DOMAIN_LENGTH}}}/)"
    rf"(?=[^/]+/[^/]{{1,{MAX_EXTENSION_NAME_LENGTH}}}(?![\s\S])){EXTENSION}(?![\s\S])"
)
EXTENSION_PATTERN = rf"^{_EXTENSION_VALUE}"
_CLIENT_NAME_SCHEMA = {"type": "string", "minLength": 1}
_PROVENANCE_CLIENT_FIELDS = ("csp.client.name", "csp.client.version")
_ENVIRONMENT_SCHEMA: dict[str, Any] = {
    "minProperties": 1,
    "propertyNames": {"type": "string", "minLength": 1},
    "properties": {
        "csp.client.name": _CLIENT_NAME_SCHEMA,
        **{
            key: {"type": "string"}
            for key in (
                "csp.client.version",
                "csp.agent_host.name",
                "csp.agent_host.version",
                "gen_ai.agent.name",
                "gen_ai.agent.version",
                "gen_ai.provider.name",
                "gen_ai.response.model",
                "gen_ai.request.reasoning.level",
                "os.type",
                "os.version",
                "host.arch",
                "process.runtime.name",
                "process.runtime.version",
            )
        },
    },
    "additionalProperties": {
        "anyOf": [
            {"type": ["string", "boolean", "number"]},
            *({"type": "array", "items": {"type": scalar}} for scalar in ("string", "boolean", "number")),
        ]
    },
    "not": {
        "additionalProperties": {
            "not": {
                "anyOf": [
                    {"type": "string", "minLength": 1},
                    {"type": ["boolean", "number"]},
                    {"type": "array", "minItems": 1},
                ]
            }
        }
    },
}


T = TypeVar("T")


def checked(check: Callable[[T], T]) -> AfterValidator:
    """Run a model check inside Pydantic, which reports only ValueError as a validation failure."""

    def validate(value: T) -> T:
        try:
            return check(value)
        except CspError as exc:
            raise ValueError(str(exc)) from exc

    return AfterValidator(validate)


def timestamp(value: str) -> str:
    matches(value, TIMESTAMP, "datetime")
    datetime.fromisoformat(value)
    return value


def uri(value: str) -> str:
    CraftUri.parse(value)
    return value


def unique(value: list) -> list:
    if len(value) != len(set(value)):
        raise ValueError("duplicate values")
    return value


def validate_tag(value: str) -> str:
    """Validate one exact topic string without changing case, spacing, or Unicode normalization."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_TAG_LENGTH:
        raise InvalidDataError("tag", f"must contain 1 to {MAX_TAG_LENGTH} Unicode code points")
    return matches(value, TAG_PATTERN, "tag")


def kind(value: str) -> str:
    return value if value in BUILTIN_KINDS else extension(value)


def environment(value: dict[str, Any]) -> dict[str, Any]:
    if not value or all(v in ("", []) for v in value.values()):
        raise ValueError("environment must have a non-empty attribute")
    properties = _ENVIRONMENT_SCHEMA["properties"]
    for key, attr in value.items():
        matches(key, r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*", "environment key")
        values = attr if isinstance(attr, list) else [attr]
        if any(type(v) not in (str, bool, int, float) for v in values):
            raise ValueError("environment values must be scalars")
        if len({type(v) if type(v) is not float else int for v in values}) > 1:
            raise ValueError("environment arrays must be homogeneous")
        if any(isinstance(v, float) and not math.isfinite(v) for v in values):
            raise ValueError("environment numbers must be finite")
        if key.startswith("csp.") and key not in properties:
            raise ValueError("unknown CSP environment attribute")
        if key in properties and not isinstance(attr, str):
            raise ValueError("standard environment attribute must be a string")
    if "csp.client.name" in value and not value["csp.client.name"]:
        raise ValueError("CSP client name must be non-empty")
    return value


def _environment_schema(schema: dict) -> None:
    schema.update(deepcopy(_ENVIRONMENT_SCHEMA))


def _provenance_environment_schema(schema: dict) -> None:
    _environment_schema(schema)
    schema["required"] = list(_PROVENANCE_CLIENT_FIELDS)


def source_url(value: str) -> str:
    matches(value, SOURCE_URL, "absolute source URL")
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https"} and not parsed.netloc:
        raise ValueError("HTTP source URLs must have an authority")
    if parsed.scheme in {"file", "csp+file"} and not parsed.path.startswith("/"):
        raise ValueError("local source URLs must use an absolute path")
    return value


def funding(value: str) -> str:
    if re.fullmatch(FUNDING_URI, value) is None:
        raise ValueError("funding must use valid URI characters and percent escapes")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or "@" in parsed.netloc or any(c.isspace() for c in value):
        raise ValueError("funding must be an HTTPS URL without credentials")
    return value


DateTime = Annotated[
    str,
    checked(timestamp),
    Field(json_schema_extra={"pattern": rf"^{TIMESTAMP}(?![\s\S])", "format": "date-time"}),
]
Digest = Annotated[
    str,
    checked(lambda v: matches(v, DIGEST, "digest")),
    Field(json_schema_extra={"pattern": rf"^{DIGEST}(?![\s\S])"}),
]
Name = Annotated[
    str,
    checked(lambda v: matches(v, NAME, "name", show_pattern=True)),
    Field(json_schema_extra={"pattern": rf"^{NAME}(?![\s\S])"}),
]
CraftId = Annotated[str, checked(craft_id), Field(json_schema_extra={"pattern": rf"^{CRAFT_ID}(?![\s\S])"})]
CraftUriText = Annotated[str, checked(uri), Field(json_schema_extra={"pattern": rf"^{CRAFT_URI}(?![\s\S])"})]
PinnedCraftUriText = Annotated[
    CraftUriText,
    checked(lambda value: matches(value, PINNED_CRAFT_URI, "CraftUri")),
    Field(json_schema_extra={"pattern": rf"^{PINNED_CRAFT_URI}(?![\s\S])"}),
]
UnpinnedCraftUriText = Annotated[
    CraftUriText,
    checked(lambda value: matches(value, UNPINNED_CRAFT_URI, "CraftUri")),
    Field(json_schema_extra={"pattern": rf"^{UNPINNED_CRAFT_URI}(?![\s\S])"}),
]
StoreUriText = Annotated[
    str,
    checked(lambda value: str(StoreUri(value))),
    Field(json_schema_extra={"pattern": rf"^{STORE_URI}(?![\s\S])"}),
]
ExtensionKey = Annotated[str, checked(extension), Field(json_schema_extra={"pattern": EXTENSION_PATTERN})]
Kind = Annotated[
    str,
    checked(kind),
    Field(json_schema_extra={"pattern": rf"^(?:{'|'.join(BUILTIN_KINDS)}|{_EXTENSION_VALUE})(?![\s\S])"}),
]
Kinds = Annotated[list[Kind], Field(min_length=1, json_schema_extra={"uniqueItems": True}), checked(unique)]
Tag = Annotated[
    str,
    checked(validate_tag),
    Field(json_schema_extra={"minLength": 1, "maxLength": MAX_TAG_LENGTH, "pattern": TAG_PATTERN}),
]
Tags = Annotated[list[Tag], checked(unique), Field(json_schema_extra={"uniqueItems": True})]
Description = Annotated[
    str,
    Field(min_length=1, max_length=1024, json_schema_extra={"pattern": DESCRIPTION_PATTERN}),
    checked(lambda v: matches(v, DESCRIPTION_PATTERN, "description")),
]
Environment = Annotated[dict[str, Any], checked(environment), Field(json_schema_extra=_environment_schema)]
Contexts = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=512)]],
    Field(max_length=32, json_schema_extra={"uniqueItems": True}),
    checked(unique),
]


def omit_optional_null_schemas(value: object) -> object:
    """Describe omitted optional fields without removing required nullable operation inputs."""
    if isinstance(value, list):
        return [omit_optional_null_schemas(item) for item in value]
    if not isinstance(value, dict):
        return value
    result: dict = {key: omit_optional_null_schemas(item) for key, item in value.items()}
    if "anyOf" in result and "default" in result and result["default"] is None:
        result["anyOf"] = [item for item in result["anyOf"] if item != {"type": "null"}]
        del result["default"]
    return result


def _optional_schema(schema: dict) -> None:
    schema.update(cast("dict", omit_optional_null_schemas(schema)))


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, json_schema_extra=_optional_schema)

    @model_validator(mode="before")
    @classmethod
    def no_null(cls, value: object) -> object:
        declared = {field.alias or name for name, field in cls.model_fields.items()}
        if isinstance(value, dict) and any(value[key] is None for key in declared & value.keys()):
            raise ValueError("omit absent optional fields instead of using null")
        return value


class Versioned(Schema):
    csp_spec: Annotated[str, Field(pattern=rf"^{re.escape(CSP_SPEC_VERSION)}$")] = Field(alias="csp_spec")


class Provenance(Schema):
    action: Literal["created", "revised"]
    at: DateTime
    by: UserUri
    environment: Annotated[
        dict[str, Any], checked(environment), Field(json_schema_extra=_provenance_environment_schema)
    ]
    parent: Digest | None = None

    @model_validator(mode="after")
    def action_fields(self) -> Self:
        if (self.action == "revised") != (self.parent is not None):
            raise ValueError("only revised events require a parent digest")
        if any(field not in self.environment for field in _PROVENANCE_CLIENT_FIELDS):
            raise ValueError("provenance environment requires CSP client name and version")
        return self


def _source_url_schema(schema: dict) -> None:
    schema.update(
        {
            "format": "uri",
            "pattern": rf"^{SOURCE_URL}(?![\s\S])",
            "if": {"pattern": "^(?:[cC][sS][pP]\\+)?[fF][iI][lL][eE]:"},
            "then": {"pattern": "^(?:[cC][sS][pP]\\+)?[fF][iI][lL][eE]:(?://[^/?#]*/|/(?!/))"},
            "allOf": [
                {"if": {"pattern": "^[hH][tT][tT][pP][sS]?:"}, "then": {"pattern": "^[hH][tT][tT][pP][sS]?://[^/?#]+"}}
            ],
        }
    )


SourceUrl = Annotated[str, checked(source_url), Field(min_length=1, json_schema_extra=_source_url_schema)]


def _evidence_reference_schema(schema: dict) -> None:
    from csp_sdk.model._records import FILE_PATH  # noqa: PLC0415

    _optional_schema(schema)
    url_schema: dict = {}
    _source_url_schema(url_schema)
    schema["allOf"] = [
        {
            "if": {"properties": {"type": {"const": "url"}}},
            "then": {"properties": {"value": url_schema}},
        },
        {"if": {"properties": {"type": {"const": "file"}}}, "then": {"properties": {"value": {"pattern": FILE_PATH}}}},
    ]


def _evidence_schema(schema: dict) -> None:
    _optional_schema(schema)
    schema["allOf"] = [
        {
            "if": {"properties": {"kind": {"const": "agent_session"}}, "required": ["kind"]},
            "then": {"properties": {"references": {"items": {"properties": {"type": {"const": "url"}}}}}},
        },
        {
            "if": {
                "properties": {
                    "references": {
                        "contains": {
                            "properties": {
                                "type": {"const": "url"},
                                "value": {"pattern": "^(?:[cC][sS][pP]\\+)?[fF][iI][lL][eE]:"},
                            },
                            "required": ["type", "value"],
                        }
                    }
                },
                "required": ["references"],
            },
            "then": {"not": {"required": ["allowed_audience"]}},
        },
    ]


def _craft_evidence_schema(schema: dict) -> None:
    schema["allOf"] = [
        {
            "items": {
                "properties": {
                    "references": {
                        "items": {
                            "if": {"properties": {"type": {"const": "file"}}},
                            "then": {"properties": {"value": {"pattern": "^[^/]+/"}}},
                        }
                    }
                }
            }
        }
    ]


class EvidenceReference(Schema):
    """A URL or a file address in the owning bundle."""

    model_config = ConfigDict(json_schema_extra=_evidence_reference_schema)

    type: Literal["url", "file"]
    value: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def address(self) -> Self:
        if self.type == "url":
            source_url(self.value)
        elif self.type == "file":
            from csp_sdk.model._records import file_path  # noqa: PLC0415

            file_path(self.value)
        return self


class Evidence(Schema):
    model_config = ConfigDict(json_schema_extra=_evidence_schema)

    summary: Annotated[str, Field(max_length=2048)]
    kind: Literal["conversation", "agent_session", "artifact", "test"] | None = None
    at: DateTime | None = None
    by: UserUri | None = None
    references: Annotated[list[EvidenceReference], Field(min_length=1)] | None = None
    environment: Environment | None = None
    result: Literal["success", "failure"] | None = None
    allowed_audience: Audience | None = Field(default=None, alias="allowed_audience")

    @model_validator(mode="after")
    def source_references(self) -> Self:
        for reference in self.references or []:
            if self.kind == "agent_session" and reference.type != "url":
                raise ValueError("agent session references must use URLs")
            if (
                reference.type == "url"
                and urlsplit(reference.value).scheme in {"file", "csp+file"}
                and self.allowed_audience is not None
            ):
                raise ValueError("file URL evidence must remain local")
        return self


class Preference(Schema):
    key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    acquire: Annotated[str, Field(min_length=1, max_length=512)]

    @model_validator(mode="after")
    def plain_text(self) -> Self:
        if re.search(r"[`*_\[\]<>]|://|(?m:^\s*(?:#|>|[-+]\s|\d+\.\s))", self.acquire):
            raise ValueError("acquire must be plain text without Markdown, links or code")
        return self


NonnegativeCount = Annotated[int, Field(ge=0)]
NonnegativeAmount = Annotated[float, Field(ge=0)]


class ModelIdentity(Schema):
    name: Annotated[str, Field(min_length=1, pattern=r"\S")]


class ModelUsage(Schema):
    model: ModelIdentity
    input_tokens: NonnegativeCount | None = Field(
        default=None, description="Total input tokens, including cache-read and cache-write tokens."
    )
    output_tokens: NonnegativeCount | None = None
    cache_read_tokens: NonnegativeCount | None = Field(
        default=None, description="Input tokens served from cache, included in input_tokens when that total is known."
    )
    cache_write_tokens: NonnegativeCount | None = Field(
        default=None,
        description="Input tokens reported as cache writes, included in input_tokens when that total is known.",
    )
    tool_call_count: NonnegativeCount | None = None
    model_response_count: NonnegativeCount | None = None
    model_cost_usd: NonnegativeAmount | None = None


class EffortSource(Schema):
    reference: SourceUrl
    window_start: DateTime | None = None
    window_end: DateTime | None = None

    @model_validator(mode="after")
    def ordered_window(self) -> Self:
        if self.window_start and self.window_end and self.window_end < self.window_start:
            raise ValueError("effort source window_end must not precede window_start")
        return self


class Effort(Schema):
    model_cost_usd: NonnegativeAmount | None = None
    agent_duration_minutes: NonnegativeAmount | None = None
    human_turn_count: NonnegativeCount | None = None
    model: ModelIdentity | None = None
    model_usage: list[ModelUsage] | None = None
    sources: list[EffortSource] | None = None


class Extension(Schema):
    allowed_audience: Audience | None = Field(default=None, alias="allowed_audience")
    value: str

    @model_validator(mode="after")
    def size(self) -> Self:
        if not 1 <= len(self.value.encode("utf-8")) <= MAX_EXTENSION_VALUE_BYTES:
            raise ValueError("extension value must be 1 to 8192 UTF-8 bytes")
        return self


class FundingLink(Schema):
    url: Annotated[
        str,
        Field(
            max_length=2048,
            description="HTTPS support destination without credentials",
            json_schema_extra={
                "format": "uri",
                "pattern": r"^https://[^/?#@\s]+([/?#][^\s]*)?(?![\s\S])",
                "allOf": [{"pattern": rf"^{FUNDING_URI}(?![\s\S])"}],
            },
        ),
        checked(funding),
    ]


Funding = Annotated[
    list[FundingLink], Field(min_length=1, description="Financial support destinations for this resource creator")
]


class RelatedCraft(Schema):
    uri: CraftUriText


class Metadata(Versioned):
    model_config = ConfigDict(extra="allow")

    id: CraftId
    name: Name
    description: Description
    kinds: Kinds
    applicability_contexts: Annotated[Contexts, Field(min_length=1)] | None = Field(
        default=None, alias="applicability_contexts"
    )
    provenance: Annotated[list[Provenance], Field(min_length=1)]
    exclusion_contexts: Contexts | None = Field(default=None, alias="exclusion_contexts")
    tags: Tags | None = None
    preferences: list[Preference] | None = None
    effort: Effort | None = None
    evidence: Annotated[list[Evidence], Field(min_length=1, json_schema_extra=_craft_evidence_schema)] | None = None
    funding: Funding | None = None
    related_crafts: list[RelatedCraft] | None = None
    extensions: (
        Annotated[
            dict[ExtensionKey, Extension],
            Field(json_schema_extra={"propertyNames": {"pattern": EXTENSION_PATTERN}}),
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def semantics(self) -> Self:
        if "intention" in self.kinds and self.kinds != ["intention"]:
            raise ValueError("intention must be the only kind")
        if self.provenance[0].action != "created" or any(p.action != "revised" for p in self.provenance[1:]):
            raise ValueError("provenance must start with creation followed by revisions")
        times = [entry.at for entry in self.provenance]
        if times != sorted(times):
            raise ValueError("provenance must be chronological")
        unique([p.key for p in self.preferences or []])
        for entry in self.evidence or []:
            for reference in entry.references or []:
                if reference.type == "file" and "/" not in reference.value:
                    raise ValueError("Craft evidence must name a asset in a folder")
        if (
            sum(len(k.encode()) + len(v.value.encode()) for k, v in (self.extensions or {}).items())
            > MAX_EXTENSIONS_BYTES
        ):
            raise ValueError("extensions exceed 65536 bytes")
        return self
