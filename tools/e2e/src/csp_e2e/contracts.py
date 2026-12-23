"""Conversation execution independent of an agent host's wire protocol."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from csp_e2e.records import Turn

Emit = Callable[[Turn], None]


@dataclass(frozen=True)
class AgentRun:
    """What a host needs to start one session: where it runs, its environment, and which plugin it loads."""

    project: Path
    workspace: Path
    env: dict[str, str]
    host: Host
    plugin: str = "dev"


class Conversation(ABC):
    @property
    @abstractmethod
    def artifacts(self) -> list[str]:
        """Paths of the host's raw logs for this session, such as its event stream and stderr, archived with the
        session's result. A conversation that leaves none returns an empty list."""

    @abstractmethod
    def turn(self, message: str, *, deadline: float, emit: Emit) -> None: ...

    @abstractmethod
    def close(self) -> None: ...


class Host(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        """The host's name, such as `claude`, recorded in each session's result. Define it as a property: a plain
        class attribute works at runtime, but type checkers reject it as an override of this property."""

    @abstractmethod
    def resolve_plugin(self, requested: str | None) -> str: ...

    @abstractmethod
    def prepare(self, run: AgentRun, base: Path) -> AgentRun: ...

    @abstractmethod
    def open(self, run: AgentRun, *, multi_turn: bool) -> Conversation: ...
