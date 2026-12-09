"""Funding links preserve creator support destinations and validate their structure."""

import pytest
import yaml
from helpers import valid_metadata
from jsonschema import Draft202012Validator

from csp_sdk.model import parse_metadata
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.schemas import document_schema


@pytest.mark.parametrize(
    "funding",
    [
        [{"url": "https://example.com/support"}],
        [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}],
    ],
)
def test_funding_objects_preserve_all_links(funding: list[dict[str, str]]) -> None:
    """Keep structured destinations in detached document views."""
    data = valid_metadata()
    data["funding"] = funding
    assert parse_metadata(yaml.safe_dump(data).encode()).document()["funding"] == funding
    assert Draft202012Validator(document_schema("craft_metadata")).is_valid(data)


@pytest.mark.parametrize(
    "funding",
    [
        "https://example.com/support",
        {},
        {"links": [{"url": "https://example.com/support"}]},
        [],
        [None],
        ["https://example.com/support"],
        [{}],
        [{"url": "https://example.com", "label": "Support"}],
        [{"url": "http://example.com"}],
        [{"url": "https://user:password@example.com"}],
        [{"url": "https://example.com/" + "x" * 2048}],
    ],
)
def test_funding_rejects_invalid_structure_and_destinations(funding: object) -> None:
    """Reject scalar funding, wrappers, and unusable support destinations."""
    data = valid_metadata()
    data["funding"] = funding
    assert not Draft202012Validator(document_schema("craft_metadata")).is_valid(data)
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump(data).encode())


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/%ZZ",
        "https://example.com/%2",
        "https://example.com/a\\b",
        "https://example.com/a\x00b",
        "https://example.com/a|b",
        "https://example.com/a\n",
    ],
)
def test_funding_rejects_invalid_uri_syntax(url: str) -> None:
    """Reject invalid octet escapes and characters independently of URI checker extras."""
    data = valid_metadata()
    data["funding"] = [{"url": url}]
    assert not Draft202012Validator(document_schema("craft_metadata")).is_valid(data)
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump(data).encode())


def test_funding_accepts_percent_encoded_uri_octets() -> None:
    """Keep valid encoded destination bytes unchanged."""
    data = valid_metadata()
    data["funding"] = [{"url": "https://example.com/a%20b?value=%25"}]
    assert parse_metadata(yaml.safe_dump(data).encode()).document()["funding"] == data["funding"]


@pytest.mark.parametrize("url", ["https://[2001:db8::1]/a?x=y#part", "https://example.com/a%5B0%5D?x=%23#part%23one"])
def test_funding_preserves_valid_uri_components(url: str) -> None:
    """Keep IPv6 authorities and encoded reserved characters unchanged."""
    data = valid_metadata()
    data["funding"] = [{"url": url}]
    assert parse_metadata(yaml.safe_dump(data).encode()).document()["funding"] == data["funding"]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a#one#two",
        "https://" + "a" * (2048 - len("https://") - 1) + "|",
        "https://example.com/a[0]",
        "https://example.com/a?x=[0]",
        "https://example.com/a#part[0]",
        "https://example.com/a\n",
    ],
)
def test_funding_rejects_invalid_uri_components(url: str) -> None:
    """Reject raw brackets in data components and extra fragment delimiters."""
    data = valid_metadata()
    data["funding"] = [{"url": url}]
    assert not Draft202012Validator(document_schema("craft_metadata")).is_valid(data)
    with pytest.raises(InvalidDataError):
        parse_metadata(yaml.safe_dump(data).encode())


def test_funding_url_limit_precedes_uri_validation() -> None:
    """Reject oversized destinations before checking their malformed URI content."""
    data = valid_metadata()
    data["funding"] = [{"url": "https://" + "a" * 2048 + "|"}]
    with pytest.raises(InvalidDataError, match="string_too_long"):
        parse_metadata(yaml.safe_dump(data).encode())
