"""Pseudonymous identities for grouping analytics events."""

import re
from typing import Annotated, cast
from uuid import uuid4

from pydantic import Field

ANALYTICS_ID_PATTERN = r"^analytics_[0-9a-f]{32}$"
ANALYTICS_ID_RE = re.compile(ANALYTICS_ID_PATTERN)
AnalyticsId = Annotated[str, Field(pattern=ANALYTICS_ID_PATTERN)]


def new_analytics_id() -> AnalyticsId:
    """Return a new pseudonymous analytics ID."""
    return cast(AnalyticsId, f"analytics_{uuid4().hex}")
