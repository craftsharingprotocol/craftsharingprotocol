"""Clock port for deterministic time-sensitive runtime behavior."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Protocol


class Clock(Protocol):
    """Time source used by services and providers."""

    def now(self) -> datetime:
        """Return the current UTC datetime."""
        ...

    def today(self) -> date:
        """Return the current UTC date."""
        ...

    def timestamp(self) -> float:
        """Return the current Unix timestamp."""
        ...


@dataclass(frozen=True)
class SystemClock:
    """Production clock backed by the system UTC clock."""

    def now(self) -> datetime:
        return datetime.now(tz=timezone.utc)

    def today(self) -> date:
        return self.now().date()

    def timestamp(self) -> float:
        return self.now().timestamp()
