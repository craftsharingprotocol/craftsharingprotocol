"""Date text used by local workspace records."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

DateStr = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
