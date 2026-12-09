"""Account identity and analytics gossip contracts."""

from abc import ABC, abstractmethod
from pathlib import Path


class HostProvider(ABC):
    """Identity scoped to a backend family and host."""

    @abstractmethod
    def current_user(self, *, host: str | None = None) -> str | None: ...

    @abstractmethod
    def configured_hosts(self) -> list[str]: ...


class AuditorExecutionError(RuntimeError):
    """An auditor did not complete an assessment. Never grants clearance."""


class AuditorRunner(ABC):
    """Run one auditor command and return its stdout after a zero exit.

    Raises ``AuditorExecutionError`` when the process cannot start, exits nonzero,
    times out, or exceeds an output limit.
    """

    @abstractmethod
    def run(self, command: list[str], *, cwd: Path, stdin: bytes, timeout: float) -> bytes: ...
