"""Valid local analytics records for storage and report boundary tests."""

from datetime import datetime, timezone

from csp.formats.craft_loaded import CraftLoadedAttributes, CraftLoadedEvent
from csp.ops.analytics.definitions import new_event_id

CRAFT_ID = "craft_4z3gq4mysx9j79mr9dby5grfgq"
OTHER_ID = "craft_3ry5622s1j9ptv7b1swjq1y9qd"
URI = f"csp+file:///crafts#{CRAFT_ID}@sha256:{'a' * 64}"


def usage_record(
    *,
    craft_uri: str | None = None,
    craft_id: str = CRAFT_ID,
    conversation_id: str | None = None,
    timestamp: str = "2026-01-10T10:00:00.000Z",
    analytics_id: str | None = "analytics_0123456789abcdef0123456789abcdef",
    event_id: str | None = None,
) -> CraftLoadedEvent:
    timestamp = (
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        .replace(tzinfo=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    return CraftLoadedEvent(
        event_id=event_id or new_event_id(),
        timestamp=timestamp,
        attributes=CraftLoadedAttributes(
            craft_uri=craft_uri or f"csp+file:///crafts#{craft_id}@sha256:{'a' * 64}",
            craft_id=craft_id,
            conversation_id=conversation_id,
            analytics_id=analytics_id,
        ),
    )
