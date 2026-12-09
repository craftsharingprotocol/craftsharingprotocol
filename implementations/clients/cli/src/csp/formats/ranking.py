"""Client-side craft ranking inputs and outputs."""

import re

from csp_sdk.model.identity import DIGEST
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

_REVISION = re.compile(rf"^{DIGEST}\Z")


class CraftRankingCandidate(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    uri: str = Field(min_length=1)
    revision: str = Field(pattern=_REVISION, validation_alias=AliasChoices("revision", "default_revision_digest"))


class CraftRankingInput(BaseModel):
    candidates: list[CraftRankingCandidate]


class RankedCraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    uri: str = Field(min_length=1)
    revision: str = Field(pattern=_REVISION)
    score: float = Field(ge=0, le=1, allow_inf_nan=False)
    reason: str = Field(min_length=1)


class CraftRankingOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ranked: list[RankedCraft] = Field(max_length=10)
