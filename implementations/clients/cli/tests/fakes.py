"""Host identity fixtures and explicit legacy gossip registrations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from csp.formats.store import StoreRegistration
from csp.providers.protocols import HostProvider


@dataclass(frozen=True)
class FixedClock:
    """Deterministic clock for tests."""

    value: datetime

    def now(self) -> datetime:
        return self.value

    def today(self) -> date:
        return self.value.date()

    def timestamp(self) -> float:
        return self.value.timestamp()


class FakeProviders(HostProvider):
    def __init__(
        self,
        *,
        username: str | None = None,
        hosts: list[str] | None = None,
        username_by_host: dict[str, str] | None = None,
    ) -> None:
        self._username = username
        self._hosts = hosts
        self._username_by_host = username_by_host or {}

    def current_user(self, *, host: str | None = None) -> str | None:
        return self._username_by_host.get(host, self._username) if host is not None else self._username

    def configured_hosts(self) -> list[str]:
        return list(self._hosts) if self._hosts is not None else ["github.com"]

    def dependencies(self) -> dict:
        return {"host_provider": self}


def register_destination(provider, store: StoreRegistration) -> None:
    """Register a clone and explicitly select it as the publishing destination."""
    provider.upsert(store)
    provider.configure(StoreRegistration(store.uri, alias=store.alias, destination=True, default_destination=True))
