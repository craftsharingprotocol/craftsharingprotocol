"""Exclude status polling and telemetry plumbing from operation counts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from csp.ops.analytics.definitions import EventDefinition

OPERATION_EXCLUSIONS = {
    "init plugin": "Host integration setup and readiness must not write workspace telemetry.",
    "config get": "Configuration polling by integrations does not represent a user operation.",
    "analytics record": "The recorder persists the supplied event; counting the recorder would double-count it.",
    "telemetry status": "Inspecting telemetry must not generate telemetry.",
    "telemetry enable": "Consent changes must not generate telemetry.",
    "telemetry disable": "Consent changes must not generate telemetry.",
    "telemetry preview": "Inspecting telemetry must not generate telemetry.",
    "telemetry notice": "Inspecting telemetry must not generate telemetry.",
    "telemetry send": "Delivery must not record itself or schedule another sender.",
}


def is_rejected(spec: EventDefinition, props: Mapping[str, Any]) -> bool:
    """Whether this event should be dropped before anything is written."""
    if spec.reject_on is None:
        return False
    return props.get(spec.reject_on) in OPERATION_EXCLUSIONS
