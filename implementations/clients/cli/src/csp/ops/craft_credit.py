"""Who made a craft, and the store it reached the user through."""

from __future__ import annotations

from csp_sdk.model import UserUri
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.metadata import CraftMetadata
from pydantic import BaseModel

from csp.store_uri import store_slug
from csp.text import untrusted_text

FOOTER_PREFIX = "⬡ Craft used:"
_MAX_LISTED = 3


class CraftCredit(BaseModel):
    """One craft's credit line with its credited creator and source store when known."""

    name: str
    author: str | None = None
    store: str | None = None

    def text(self) -> str:
        credit = " ".join(
            part
            for part in (
                f"credited creator {untrusted_text(self.author)}" if self.author else "",
                f"via {self.store}" if self.store else "",
            )
            if part
        )
        return f"{self.name} · {credit}" if credit else self.name


def author_handle(user: UserUri) -> str:
    return f"@{user.username}"


def store_label(store: StoreUri) -> str:
    return store_slug(store) or str(store)


def credit_from_metadata(metadata: CraftMetadata, store: StoreUri | None = None) -> CraftCredit:
    return CraftCredit(
        name=metadata.name,
        author=author_handle(metadata.authors[0]) if metadata.authors else None,
        store=store_label(store) if store is not None else None,
    )


def format_footer(credits: list[CraftCredit]) -> str:
    """One line per craft, or one joined line once there are more than a few."""
    if not credits:
        return ""
    if len(credits) > _MAX_LISTED:
        return f"{FOOTER_PREFIX} {', '.join(c.name for c in credits)}"
    return "\n".join(f"{FOOTER_PREFIX} {c.text()}" for c in credits)
