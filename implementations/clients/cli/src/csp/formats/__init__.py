"""Workspace record schemas with no workspace I/O dependency."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from csp.formats.craft_loaded import CraftLoadedEvent as CraftLoadedEvent
    from csp.formats.craft_state import AuditFinding as AuditFinding
    from csp.formats.craft_state import StageAuditOutput as StageAuditOutput
    from csp.formats.versioned import SCHEMA_VERSION_KEY as SCHEMA_VERSION_KEY
    from csp.formats.versioned import VersionedModel as VersionedModel

_EXPORTS = {
    "AuditFinding": "csp.formats.craft_state",
    "StageAuditOutput": "csp.formats.craft_state",
    "CraftLoadedEvent": "csp.formats.craft_loaded",
    "SCHEMA_VERSION_KEY": "csp.formats.versioned",
    "VersionedModel": "csp.formats.versioned",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
