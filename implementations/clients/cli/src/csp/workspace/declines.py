"""Local craft decline identities, metadata, and records."""

from dataclasses import dataclass
from typing import Literal

from csp_sdk.model import DateTime
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CRAFT_ID, DIGEST, matches
from pydantic import BaseModel, ConfigDict, Field

from csp.types import DateStr

DeclineAction = Literal["search", "publish"]
DECLINE_TARGET_PATTERN = rf"(?:{CRAFT_ID}|{DIGEST})"


def validate_decline_target(value: str) -> str:
    """Require a complete CraftId or revision digest."""
    try:
        return matches(value, DECLINE_TARGET_PATTERN, "decline target (CraftId or full revision digest)")
    except CspError as exc:
        raise ValueError(str(exc)) from exc


class Decline(BaseModel):
    """The recorded time and explanation of a local decline."""

    model_config = ConfigDict(extra="forbid")

    at: DateTime | DateStr = Field(
        description=(
            "When the decline was recorded, as a quoted UTC timestamp with millisecond precision."
            " Existing date-only records retain their original YYYY-MM-DD value."
        )
    )
    reason: str | None = Field(
        default=None,
        min_length=1,
        max_length=2048,
        pattern=r"\S",
        description="Optional explanation of why this craft or revision was declined",
    )


@dataclass(frozen=True)
class DeclineRecord:
    target: str
    action: DeclineAction
    at: str
    reason: str | None
