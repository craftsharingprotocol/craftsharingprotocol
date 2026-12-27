"""Deterministic redaction before the clean agent, and restoration by audience."""

from __future__ import annotations

import pytest

from csp.workflow.redaction import (
    ALL_CATEGORIES,
    PRIVATE_CATEGORIES,
    RedactionError,
    Redactor,
    restorable,
)

GITHUB_TOKEN = "ghp_" + "A1b2C3d4" * 5
AWS_KEY_ID = "AKIA" + "ABCDEFGHIJKLMNOP"
JWT_HEADER = "eyJ" + "hbGciOiJIUzI1NiJ9"
JWT = ".".join((JWT_HEADER, "eyJ" + "zdWIiOiIxMjM0In0", "c2lnbmF0dXJlMTIz"))
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----"


@pytest.mark.parametrize(
    ("text", "value", "category"),
    [
        (f"export GITHUB_TOKEN={GITHUB_TOKEN}", GITHUB_TOKEN, "token"),
        (f"key {AWS_KEY_ID} here", AWS_KEY_ID, "token"),
        (f"jwt {JWT}", JWT_HEADER, "token"),
        (PRIVATE_KEY, "b3BlbnNzaC1rZXktdjEAAAAA", "key"),
        ('curl -H "Authorization: Bearer abc123def456"', "abc123def456", "credential"),
        ("X-Api-Token: 9f8e7d6c5b4a", "9f8e7d6c5b4a", "credential"),
        ("https://svc:S3cr3t!@jira.example.com/api", "svc:S3cr3t!", "credential"),
        ("curl -u admin:Hunter2024 https://api.example.com", "admin:Hunter2024", "credential"),
        ("password=Hunter2024!", "Hunter2024!", "credential"),
        ('"client_secret": "x7Yq-29Lm"', "x7Yq-29Lm", "credential"),
        ("//registry.npmjs.org/:_authToken=npm-abc-123", "npm-abc-123", "credential"),
        ("open /Users/jdoe/projects/app", "jdoe", "user"),
        ("C:\\Users\\jdoe\\app", "jdoe", "user"),
        ("mail jane.doe@acme.com today", "jane.doe@acme.com", "email"),
        ("call jira.acme.internal first", "jira.acme.internal", "host"),
        ("router.home.arpa", "router.home.arpa", "host"),
        ("ssh 10.20.30.40", "10.20.30.40", "ip"),
        ("ssh fd12:3456:789a::1 now", "fd12:3456:789a::1", "ip"),
        ("ping fe80::1%eth0.", "fe80::1%eth0", "ip"),
        ("listen on [fd00:abcd::10]:8080", "fd00:abcd::10", "ip"),
        ("mapped ::ffff:10.0.0.1", "::ffff:10.0.0.1", "ip"),
    ],
)
def test_matched_values_are_replaced_by_a_typed_placeholder(text: str, value: str, category: str) -> None:
    redacted = Redactor().redact(text)

    assert value not in redacted
    assert f"⟦csp-{category}-1⟧" in redacted


@pytest.mark.parametrize(
    "text",
    [
        "Set {{csp_pref.api_token}} first. password={{csp_pref.db_password}}",
        "Authorization: Bearer $TOKEN and Authorization: Bearer <token>",
        "Password: required",
        "password=YOUR_PASSWORD and /Users/YOUR_NAME/app",
        "token: changeme",
        "write to /Users/you/projects or /home/user/app",
        "mail alice@example.com or bob@corp.test",
        "git clone git@github.com:owner/repo.git",
        "build.corp.example and docs.internal.example.com",
        "127.0.0.1, 0.0.0.0, 192.0.2.10, 8.8.8.8",
        "::1, ::, 2001:db8::5, 2606:4700::1111",
        "std::vector at 12:30:45, MAC aa:bb:cc:dd:ee:ff",
    ],
)
def test_safe_values_are_not_redacted(text: str) -> None:
    """Covers preference tokens, variables, templates and constant-style placeholders; prose words
    after a credential key; generic home-folder names; reserved example emails and git SSH addresses;
    reserved example hosts; loopback, unspecified, documentation and public IPs; and code, times and
    MAC addresses.
    """
    assert Redactor().redact(text) == text


def test_one_value_gets_one_placeholder_and_numbering_is_stable() -> None:
    text = "jira.acme.internal, wiki.acme.internal, jira.acme.internal"

    first, second = Redactor().redact(text), Redactor().redact(text)

    assert first == "⟦csp-host-1⟧, ⟦csp-host-2⟧, ⟦csp-host-1⟧"
    assert second == first


def test_a_header_holding_a_known_token_is_replaced_once() -> None:
    redacted = Redactor().redact(f"Authorization: Bearer {GITHUB_TOKEN}")

    assert redacted == "Authorization: Bearer ⟦csp-token-1⟧"


def test_restore_puts_back_allowed_values() -> None:
    redactor = Redactor()
    redacted = redactor.redact("jira.acme.internal and jane.doe@acme.com")

    assert redactor.restore(redacted, where="CRAFT.md", categories=PRIVATE_CATEGORIES) == (
        "jira.acme.internal and jane.doe@acme.com"
    )
    assert redactor.restore("csp-host-1", where="CRAFT.md", categories=PRIVATE_CATEGORIES) == "csp-host-1"


@pytest.mark.parametrize(
    ("text", "categories"),
    [
        ("call jira.acme.internal", frozenset()),
        ("password=Hunter2024!", PRIVATE_CATEGORIES),
        ("open /Users/jdoe/app", PRIVATE_CATEGORIES),
    ],
)
def test_a_placeholder_the_audience_may_not_see_is_refused(text: str, categories: frozenset[str]) -> None:
    redactor = Redactor()
    redacted = redactor.redact(text)

    with pytest.raises(RedactionError, match="may not see") as raised:
        redactor.restore(redacted, where="CRAFT.md", categories=categories)
    assert "jira.acme.internal" not in str(raised.value)
    assert "Hunter2024" not in str(raised.value)


@pytest.mark.parametrize("changed", ["⟦csp-host-2⟧", "⟦csp-host-1", "csp-host-1⟧", "⟦csp-email-1⟧"])
def test_a_changed_or_invented_placeholder_is_refused(changed: str) -> None:
    redactor = Redactor()
    redactor.redact("jira.acme.internal")

    with pytest.raises(RedactionError, match="changed or invented"):
        redactor.restore(f"see {changed}", where="CRAFT.md", categories=ALL_CATEGORIES)


def test_data_is_redacted_and_restored_by_value() -> None:
    redactor = Redactor()
    data = {"host": "jira.acme.internal", "hosts": ["10.20.30.40"], "count": 3}

    redacted = redactor.redact_data(data)

    assert redacted == {"host": "⟦csp-host-1⟧", "hosts": ["⟦csp-ip-1⟧"], "count": 3}
    assert redactor.restore_data(redacted, where="preferences.yml", categories=ALL_CATEGORIES) == data


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        (["personal"], PRIVATE_CATEGORIES),
        (["shared", "organization"], PRIVATE_CATEGORIES),
        (["organization", "public"], frozenset()),
        (["organization", None], frozenset()),
    ],
)
def test_private_values_are_restorable_only_when_no_reader_may_be_anyone(
    scopes: list[str | None], expected: frozenset[str]
) -> None:
    assert restorable(scopes) == expected
