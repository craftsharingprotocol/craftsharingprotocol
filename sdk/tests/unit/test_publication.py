"""Author-approved audience scopes and local data at publication boundaries."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from helpers import build_revision, valid_metadata

from csp_sdk.backend import StoreAudience
from csp_sdk.model._metadata import timestamp
from csp_sdk.model.errors import PublicationPolicyError
from csp_sdk.model.publication import index_timestamp, utc_timestamp
from csp_sdk.model.revision import File, check_publication, filter_for_destination, verify_revision

SCOPES = ["personal", "shared", "organization", "public"]


@pytest.mark.parametrize("allowed", [None, *SCOPES])
@pytest.mark.parametrize("destination", [None, *SCOPES])
def test_publication_and_filter_agree_on_scope(allowed: str | None, destination: str | None) -> None:
    """Filtering and rejection agree for every allowed and destination scope pairing."""
    audience = None if destination is None else StoreAudience(scope=destination)
    entry = {"summary": "Observed"}
    if allowed is not None:
        entry["allowed_audience"] = {"scope": allowed}
    data = valid_metadata() | {
        "evidence": [entry],
        "extensions": {
            "example.com/x": {
                "value": "Observed",
                **({"allowed_audience": {"scope": allowed}} if allowed else {}),
            }
        },
    }
    revision = verify_revision(*build_revision(data))
    permitted = allowed == "public" or (allowed is not None and destination in {"personal", allowed})
    if permitted:
        check_publication(revision, audience=audience)
    else:
        with pytest.raises(PublicationPolicyError) as error:
            check_publication(revision, audience=audience)
        assert error.value.code == "audience_mismatch"
        assert error.value.path == "evidence[0].allowed_audience"
    filtered = filter_for_destination(data, audience=audience)
    assert bool(filtered.get("evidence")) is permitted
    assert bool(filtered["extensions"]) is permitted
    check_publication(verify_revision(*build_revision(filtered)), audience=audience)
    assert data["evidence"] == [entry]


@pytest.mark.parametrize("path", ["local/preferences.yml", "references/preferences.yml"])
def test_resolved_preferences_remain_local(path: str) -> None:
    """Resolved preference files cannot leave the workspace."""
    revision = verify_revision(*build_revision(extra=[File(path, b"x")]))
    with pytest.raises(PublicationPolicyError, match="resolved preferences") as error:
        check_publication(revision, audience=StoreAudience(scope="personal"))
    assert error.value.code == "local_data"


def test_effort_sources_remain_local() -> None:
    """Local session source references cannot enter published revisions."""
    revision = verify_revision(*build_revision(valid_metadata() | {"effort": {"sources": []}}))
    with pytest.raises(PublicationPolicyError) as error:
        check_publication(revision, audience=StoreAudience(scope="personal"))
    assert error.value.code == "local_data"


@pytest.mark.parametrize("destination", SCOPES)
def test_unknown_fields_are_published_unchanged(destination: str) -> None:
    """Unknown top-level fields pass the publication policy and survive destination filtering."""
    data = valid_metadata() | {"x-team": {"owner": "ops"}}
    revision = verify_revision(*build_revision(data))
    audience = StoreAudience(scope=destination)
    check_publication(revision, audience=audience)
    assert filter_for_destination(data, audience=audience)["x-team"] == {"owner": "ops"}


def test_filter_preserves_order_and_input() -> None:
    """Sanitization preserves entry order and the original local metadata."""
    evidence = [
        {"summary": "First", "allowed_audience": {"scope": "public"}},
        {"summary": "Hidden", "allowed_audience": {"scope": "organization"}},
        {"summary": "Second", "allowed_audience": {"scope": "public"}},
    ]
    data = valid_metadata() | {"evidence": evidence}
    filtered = filter_for_destination(data, audience=StoreAudience(scope="public"))
    assert [entry["summary"] for entry in filtered["evidence"]] == ["First", "Second"]
    assert data["evidence"] == evidence


@pytest.mark.parametrize("previous", ["2026-10-20T00:00:00.000Z", "2026-10-21T00:00:00.000Z"])
def test_index_timestamp_advances_across_repeated_or_backward_clock(previous: str) -> None:
    """A repeated or backward clock still produces a fresh index precondition."""
    value = index_timestamp(datetime(2026, 10, 20, tzinfo=UTC), previous)
    assert value == previous.replace(".000Z", ".001Z")


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 11, 5, 14, 3, 22, 418_999, tzinfo=UTC),
        datetime(2026, 11, 5, 9, 3, 22, 418_999, tzinfo=timezone(timedelta(hours=-5))),
    ],
    ids=["utc", "offset"],
)
def test_utc_timestamp_is_a_protocol_timestamp_in_utc(now: datetime) -> None:
    """Any timezone becomes UTC, truncated to milliseconds, with a Z suffix."""
    value = utc_timestamp(now)
    assert value == "2026-11-05T14:03:22.418Z"
    assert timestamp(value) == value
