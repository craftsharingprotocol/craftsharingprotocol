"""Stable error grouping and deterministic diagnostic example selection."""

import hashlib
import json

from csp.formats.error_report import ErrorReport


def error_fingerprint(report: ErrorReport) -> str:
    # Use the root type and nearest owned failure frame, excluding caller noise.
    frame = next((exc.frames[-1] for exc in reversed(report.exceptions) if exc.frames), None)
    locations = [(report.exceptions[-1].type, frame.model_dump(by_alias=True) if frame else None)]
    if any(exc.is_exception_group for exc in report.exceptions):
        locations = [
            (exc.type, exc.frames[-1].model_dump(by_alias=True) if exc.frames else None) for exc in report.exceptions
        ]
    return hashlib.sha256(json.dumps(locations, sort_keys=True).encode()).hexdigest()


def report_quality(report: ErrorReport) -> tuple[bool, bool, bool]:
    return (
        any(exc.frames for exc in report.exceptions),
        any(exc.source == "cause" for exc in report.exceptions),
        not report.truncated,
    )
