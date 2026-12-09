"""Tests for csp.providers.github.github_urls."""

from __future__ import annotations

from csp.providers.github.github_urls import parse_repo_url


def test_parses_github_com_url() -> None:
    assert parse_repo_url("https://github.com/craftsharingprotocol/craftsharingprotocol") == (
        "github.com",
        "craftsharingprotocol/craftsharingprotocol",
    )


def test_parses_enterprise_url() -> None:
    assert parse_repo_url("https://ghe.example.com/dev/csp") == ("ghe.example.com", "dev/csp")


def test_strips_trailing_slash() -> None:
    assert parse_repo_url("https://github.com/craftsharingprotocol/craftsharingprotocol/") == (
        "github.com",
        "craftsharingprotocol/craftsharingprotocol",
    )


def test_none_for_empty_string() -> None:
    assert parse_repo_url("") is None


def test_none_for_missing_owner_or_repo() -> None:
    assert parse_repo_url("https://github.com/ServiceNow") is None


def test_none_for_bare_owner_repo_without_host() -> None:
    assert parse_repo_url("craftsharingprotocol/craftsharingprotocol") is None
