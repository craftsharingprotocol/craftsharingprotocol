"""Portable audience scopes for access observations and sharing intent."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

AudienceScope = Literal["personal", "shared", "organization", "public"]


class Audience(BaseModel):
    """An audience scope without recipient identities or access guarantees."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    scope: AudienceScope
