"""Local store registration settings."""

from dataclasses import dataclass

from csp_sdk.model.identity import StoreUri, UserUri


@dataclass(frozen=True)
class StoreRegistration:
    """Local store selection."""

    uri: StoreUri
    alias: str | None = None
    source: bool = False
    trusted: bool = False
    destination: bool = False
    default_destination: bool = False
    user_uri: UserUri | None = None
