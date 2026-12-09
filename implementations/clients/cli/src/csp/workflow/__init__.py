"""Workflow exchange contracts for sessions and operational pipelines."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from csp.workflow.outputs import CraftHintType as CraftHintType
    from csp.workflow.outputs import ForgeGatherOutput as ForgeGatherOutput
    from csp.workflow.outputs import ForgeHintItem as ForgeHintItem
    from csp.workflow.outputs import ForgeHintParseWarning as ForgeHintParseWarning
    from csp.workflow.outputs import ForgeHintsOutput as ForgeHintsOutput

_EXPORTS = {
    "CraftHintType": "csp.workflow.outputs",
    "ForgeGatherOutput": "csp.workflow.outputs",
    "ForgeHintItem": "csp.workflow.outputs",
    "ForgeHintParseWarning": "csp.workflow.outputs",
    "ForgeHintsOutput": "csp.workflow.outputs",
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
