"""Craft-load records persisted in the analytics directory."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from csp.formats.events import AnalyticsEvent, EventAttribution


class CraftLoadedAttributes(EventAttribution):
    craft_uri: Annotated[str, Field(alias="csp.craft.uri")]
    craft_id: Annotated[str, Field(alias="csp.craft.id")]


class CraftLoadedEvent(AnalyticsEvent[CraftLoadedAttributes]):
    """One verified exact-revision content delivery in csp.craft.loaded.jsonl."""

    event_name: Literal["csp.craft.loaded"] = "csp.craft.loaded"
    attributes: CraftLoadedAttributes
