"""The telemetry disclosure matches what a batch actually carries."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from csp.formats.error_report import ErrorException, ErrorFrame, ErrorReport
from csp.ops.analytics.definitions import all_event_definitions
from csp.ops.analytics.notice import (
    DIMENSION_DESCRIPTIONS,
    documented_keys,
    event_properties,
    render_notice,
)
from csp.providers.posthog import build_posthog_event
from csp_cli_tools.notice_doc import PAGE, render_body, splice

ANALYTICS_ID = "analytics_0123456789abcdef0123456789abcdef"
FORBIDDEN = {
    "csp.craft.uri",
    "csp.craft.name",
    "gen_ai.conversation.id",
    "gen_ai.agent.name",
    "enduser.pseudo.id",
    "$ip",
}


def _error_report() -> ErrorReport:
    frame = ErrorFrame(module="csp.cli", filename="csp/cli.py", function="run", lineno=1)
    return ErrorReport(
        exceptions=(ErrorException(type="ValueError", frames=(frame,), exception_id=0),),
        python_version="3.11.0",
        os="linux",
    )


def _built_event(spec) -> dict:
    is_error = spec.event_name == "csp.error.captured"
    dimensions = {name: "x" for name in spec.dimensions}
    dimensions["csp.telemetry.environment"] = "development"
    return build_posthog_event(
        event_name=spec.event_name,
        analytics_id=ANALYTICS_ID,
        date="2026-01-01",
        dimensions=dimensions,
        counts=spec.tally.properties(spec.tally.seed()),
        event_ids=("evt_" + "a" * 32,),
        error_report=_error_report() if is_error else None,
    )


def test_notice_accounts_for_every_property_a_batch_carries() -> None:
    carried: set[str] = set()
    for spec in all_event_definitions():
        event = _built_event(spec)
        carried.update(event["properties"])
        carried.add("distinct_id")
    assert carried == documented_keys()


def test_no_forbidden_property_is_disclosed_or_carried() -> None:
    assert not FORBIDDEN & documented_keys()


def test_every_dimension_has_a_description() -> None:
    for spec in all_event_definitions():
        for name in spec.dimensions:
            if name != "csp.error.fingerprint":
                assert name in DIMENSION_DESCRIPTIONS, f"{spec.event_name} dimension {name} is undisclosed"
        assert event_properties(spec)


def test_notice_names_every_event() -> None:
    text = render_notice()
    for description in DIMENSION_DESCRIPTIONS.values():
        assert description in text


def test_analytics_page_matches_the_rendered_notice() -> None:
    page = PAGE.read_text()
    assert splice(page, render_body()) == page, "run `make schemas`"


@pytest.mark.parametrize(
    "filename",
    [
        "/Users/alice/project/app.py",
        "Users/alice/project/app.py",
        "../project/app.py",
        "C:/Users/alice/app.py",
        "project/app.py",
    ],
)
def test_error_frames_reject_paths_outside_csp(filename: str) -> None:
    with pytest.raises(ValidationError):
        ErrorFrame(module="csp.cli", filename=filename, function="run", lineno=1)
