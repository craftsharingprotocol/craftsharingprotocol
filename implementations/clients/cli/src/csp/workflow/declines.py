"""Local search and publishing decisions across stores."""

from csp_sdk.model.publication import utc_timestamp

from csp.workspace import Workspace
from csp.workspace.declines import DeclineAction, DeclineRecord


def set_declined(
    ws: Workspace,
    value: str,
    *,
    declined: bool,
    reason: str | None = None,
    action: DeclineAction = "search",
) -> str:
    """Record or remove one craft or revision without contacting a backend."""
    provider = ws.vault.declines_fs_provider()
    if declined:
        at = utc_timestamp(ws.clock.now())
        provider.add(action, value, at=at, reason=reason)
        return f"Declined {action} for {value}."
    if not provider.remove(action, value):
        return f"{value} was not declined."
    return f"Removed {action} decline for {value}. Other matching declines, if any, remain in effect."


def list_declines(ws: Workspace, action: DeclineAction | None = None) -> list[DeclineRecord]:
    return ws.vault.declines_fs_provider().list(action)


def require_publishable(ws: Workspace, craft_id: str, digest: str) -> None:
    """Enforce whole-craft and exact-revision publishing declines across destinations."""
    provider = ws.vault.declines_fs_provider()
    for target in (craft_id, digest):
        record = provider.get("publish", target)
        if record is not None:
            reason = f": {record.reason}" if record.reason else ""
            raise ValueError(
                f"Publishing declined for {record.target}{reason}. "
                f"Remove it with `csp craft declines remove '{record.target}' --publish` before publishing."
            )
