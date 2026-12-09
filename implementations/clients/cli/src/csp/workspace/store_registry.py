"""Workspace-local stores.yml registry models."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, Optional

from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri, UserUri, exact_store
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from csp.formats.store import StoreRegistration
from csp.formats.versioned import WorkspaceConfigModel
from csp.store_uri import https_store_input

STORE_TARGET_HELP = "Known alias, StoreUri such as csp+https://github.com/alice/crafts, or its https:// URL"


def resolve_store_uri(value: str, stores: Sequence[StoreRegistration]) -> StoreUri:
    """Resolve a workspace alias, a StoreUri or its https URL without applying selection policy."""
    for store in stores:
        if store.alias == value:
            return store.uri
    try:
        return exact_store(StoreUri(https_store_input(value)))
    except (CspError, ValueError) as exc:
        raise ValueError(
            f"Unknown store {value!r}; supply a known alias from stores.yml or a valid StoreUri "
            "such as csp+https://github.com/alice/crafts (its https:// URL also works)"
        ) from exc


class StoreEntry(BaseModel):
    """One local store registration."""

    model_config = {"populate_by_name": True}

    user_uri: UserUri | None = Field(default=None, description="Account override for this store")
    alias: Optional[str] = Field(
        default=None, description="Short local name accepted in place of the URI on the command line"
    )
    source: bool = Field(default=False, strict=True, description="Source membership")
    trusted: bool = Field(
        default=False, strict=True, description="Explicit source trust; does not grant access or bypass verification"
    )
    destination: bool = Field(default=False, strict=True, description="Publishing destination membership")
    default_destination: bool = Field(
        default=False, strict=True, alias="default_destination", description="Default publishing destination selection"
    )

    @model_validator(mode="after")
    def _validate_selection(self) -> StoreEntry:
        if self.trusted and not self.source:
            raise ValueError("Only a source can be trusted")
        if self.default_destination and not self.destination:
            raise ValueError("The default destination must be a destination")
        if self.alias is not None and (
            not self.alias or self.alias != self.alias.strip() or any(c in self.alias for c in ":/\\")
        ):
            raise ValueError("Store aliases must be nonempty names, not URIs")
        return self


class StoresConfig(WorkspaceConfigModel):
    """Model for stores.yml."""

    model_config = ConfigDict(populate_by_name=True)

    schema_version: Literal[4] = Field(
        default=4,
        alias="schema_version",
        description=(
            "stores.yml format version."
            " A reader seeing a version greater than the one it implements SHOULD refuse the file."
        ),
    )

    stores: dict[str, StoreEntry] = Field(
        default_factory=dict,
        description="Registered stores keyed by their StoreUri string",
    )

    @field_validator("stores", mode="before")
    @classmethod
    def _normalize_store_keys(cls, stores: object) -> object:
        if not isinstance(stores, dict):
            return stores
        normalized = {}
        for key, raw_entry in stores.items():
            entry = raw_entry
            try:
                uri = exact_store(StoreUri(key))
                if isinstance(entry, dict) and "uri" in entry:
                    if exact_store(StoreUri(entry["uri"])) != uri:
                        raise ValueError("Store keys must match unique store URIs")
                    entry = {field: value for field, value in entry.items() if field != "uri"}
            except CspError as exc:
                raise ValueError(str(exc)) from exc
            if str(uri) in normalized:
                raise ValueError("Store keys must match unique store URIs")
            normalized[str(uri)] = entry
        return normalized

    @model_validator(mode="after")
    def _validate_registrations(self) -> StoresConfig:
        aliases: set[str] = set()
        defaults = 0
        for entry in self.stores.values():
            if entry.alias is not None:
                if entry.alias in aliases:
                    raise ValueError(f"Duplicate store alias {entry.alias!r}")
                aliases.add(entry.alias)
            defaults += entry.default_destination
        if defaults > 1:
            raise ValueError("Only one default destination is allowed")
        return self
