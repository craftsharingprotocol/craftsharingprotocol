"""PostHog wire concerns: the project key, batch framing, and HTTP delivery."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.request import Request, urlopen

from csp.formats.error_report import (
    MAX_ERROR_EXCEPTIONS,
    MAX_ERROR_FRAMES,
    MODULE_PATTERN,
    ErrorException,
    ErrorFrame,
    ErrorReport,
)

# Public PostHog project key. Write-only ingest identifier, not a secret.
POSTHOG_PROJECT_ID = "phc_zwrpoyZJ6G8A2Y5pVc9R5qaHv5yMf3G4KX3wBbec2pMK"


def capture_error(exception: Exception) -> ErrorReport | None:
    """Normalize with the SDK while CSP retains sole ownership of network delivery."""
    from posthog import Posthog

    reports: list[ErrorReport] = []

    def retain(event: dict[str, Any]) -> None:
        try:
            reports.append(_sanitize_error(event["properties"]["$exception_list"]))
        except Exception:
            return None
        return None

    client = Posthog(
        POSTHOG_PROJECT_ID,
        send=False,
        before_send=retain,
        enable_exception_autocapture=False,
        capture_exception_code_variables=False,
    )
    try:
        client.capture_exception(exception)
    finally:
        client.shutdown()
    return reports[0] if reports else None


def _sanitize_error(exceptions: list[dict[str, Any]]) -> ErrorReport:
    sanitized = []
    truncated = len(exceptions) > MAX_ERROR_EXCEPTIONS
    selected = exceptions if not truncated else [*exceptions[: MAX_ERROR_EXCEPTIONS - 1], exceptions[-1]]
    retained_ids = {exception["mechanism"]["exception_id"] for exception in selected}
    for exception in selected:
        frames = [
            ErrorFrame(
                module=frame["module"],
                filename=frame["module"].replace(".", "/")
                + ("/__init__.py" if (frame.get("filename") or "").endswith("__init__.py") else ".py"),
                function=frame["function"],
                lineno=frame["lineno"],
            )
            for frame in exception.get("stacktrace", {}).get("frames", [])
            if re.fullmatch(MODULE_PATTERN, frame.get("module") or "")
        ]
        truncated |= len(frames) > MAX_ERROR_FRAMES
        mechanism = exception["mechanism"]
        parent_id = mechanism.get("parent_id")
        parent_id = parent_id if parent_id in retained_ids else None
        sanitized.append(
            ErrorException(
                type=exception["type"],
                frames=tuple(frames[-MAX_ERROR_FRAMES:]),
                exception_id=mechanism["exception_id"],
                parent_id=parent_id,
                source=mechanism.get("source") if parent_id is not None else None,
                is_exception_group=mechanism.get("is_exception_group", False),
            )
        )
    report = ErrorReport(
        exceptions=tuple(sanitized),
        truncated=truncated,
        python_version=".".join(map(str, sys.version_info[:3])),
        os=sys.platform if sys.platform in {"linux", "darwin", "win32"} else "other",
    )
    # Leave room for the event envelope inside the existing 8 KiB record limit.
    while len(report.model_dump_json(by_alias=True).encode()) > 4096:
        index = max(range(len(report.exceptions)), key=lambda i: len(report.exceptions[i].frames))
        item = report.exceptions[index]
        if not item.frames:
            raise ValueError("diagnostic metadata exceeds report limit")
        reduced = item.model_copy(update={"frames": item.frames[1:]})
        report = report.model_copy(
            update={
                "exceptions": (*report.exceptions[:index], reduced, *report.exceptions[index + 1 :]),
                "truncated": True,
            }
        )
    return report


def error_properties(report: ErrorReport) -> dict[str, Any]:
    exceptions = []
    for exception in report.exceptions:
        mechanism = exception.model_dump(
            by_alias=True, include={"exception_id", "parent_id", "source", "is_exception_group"}, exclude_none=True
        )
        exceptions.append(
            {
                "type": exception.type,
                "value": "",
                "mechanism": {
                    "type": "chained" if exception.parent_id is not None else "generic",
                    "handled": False,
                    **mechanism,
                },
                "stacktrace": {
                    "type": "raw",
                    "frames": [
                        {
                            **frame.model_dump(by_alias=True),
                            "platform": "python",
                            "in_app": True,
                        }
                        for frame in exception.frames
                    ],
                },
            }
        )
    return {
        "$exception_list": exceptions,
        "$exception_level": "error",
        "$exception_handled": False,
        "csp.error.truncated": report.truncated,
        "$python_version": report.python_version,
        "$os": report.os,
    }


def build_posthog_event(
    *,
    event_name: str,
    analytics_id: str,
    date: str,
    dimensions: Mapping[str, str],
    counts: Mapping[str, int],
    event_ids: Sequence[str],
    error_report: ErrorReport | None = None,
) -> dict[str, Any]:
    material = json.dumps(
        [analytics_id, event_name, date, sorted(dimensions.items()), sorted(event_ids)], separators=(",", ":")
    )
    digest = hashlib.sha256(material.encode()).hexdigest()
    properties = dict(dimensions)
    properties.pop("csp.error.fingerprint", None)
    if properties.get("csp.telemetry.environment") == "production":
        properties.pop("csp.telemetry.environment")
    return {
        "event": "$exception" if error_report else event_name,
        "distinct_id": analytics_id,
        "uuid": f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}",
        "timestamp": f"{date}T00:00:00Z",
        "properties": {
            "$lib": "csp-cli",
            **properties,
            **{f"csp.agg.{key}": value for key, value in counts.items()},
            "csp.agg.date": date,
            "$process_person_profile": False,
            "$geoip_disable": True,
            **(
                {**error_properties(error_report), "$exception_fingerprint": dimensions["csp.error.fingerprint"]}
                if error_report
                else {}
            ),
        },
    }


def build_batch_payload(events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Wrap already-built single-event payloads into one PostHog /batch/ request."""
    return {
        "api_key": POSTHOG_PROJECT_ID,
        "batch": list(events),
    }


def send_posthog(payload: dict[str, Any]) -> None:
    """Return only after the batch endpoint confirms HTTP delivery."""
    request = Request(  # noqa: S310
        "https://app.posthog.com/batch/",
        data=json.dumps(payload, separators=(",", ":")).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=5) as response:  # noqa: S310
        if not 200 <= response.status < 300:
            raise OSError(f"Telemetry endpoint returned HTTP {response.status}")
