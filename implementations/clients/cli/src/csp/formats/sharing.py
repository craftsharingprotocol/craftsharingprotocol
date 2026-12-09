"""Destination facts a craft is prepared and reviewed for."""

from __future__ import annotations

import re
from typing import Annotated

from csp_sdk.backend import StoreAudience
from csp_sdk.model.identity import DIGEST
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

# ``\Z`` keeps Python from accepting a trailing newline. JSON Schema consumers use ECMAScript regexes,
# which have no ``\Z``, so the published schema anchors with ``$``.
Digest = Annotated[
    str,
    Field(pattern=re.compile(rf"^{DIGEST}\Z")),
    WithJsonSchema({"type": "string", "pattern": f"^{DIGEST}$"}),
]


class SharingConditions(BaseModel):
    """The destination facts used to prepare a copy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    store_metadata_digest: Digest
    store_audience: StoreAudience | None = None
