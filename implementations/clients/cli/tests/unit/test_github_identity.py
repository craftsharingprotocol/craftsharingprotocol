"""GitHub account discovery retains the cause and portable error classification."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
from csp_sdk.errors import PermissionDeniedError, UnauthenticatedError, UnavailableError, document

from csp.providers.github.gh import get_username


@pytest.mark.parametrize(
    ("exit_code", "stderr", "error_type", "reason", "status"),
    [
        (4, "Run gh auth login", UnauthenticatedError, "credential_unavailable", None),
        (1, "gh: Bad credentials (HTTP 401)", UnauthenticatedError, "credential_rejected", 401),
        (1, "gh: forbidden (HTTP 403)", PermissionDeniedError, "http_error", 403),
        (1, "gh: insufficient scope (HTTP 403)", PermissionDeniedError, "insufficient_scope", 403),
        (1, "gh: API rate limit exceeded (HTTP 403)", UnavailableError, "rate_limited", 403),
        (1, "gh: too many requests (HTTP 429)", UnavailableError, "rate_limited", 429),
        (1, "gh: server error (HTTP 503)", UnavailableError, "http_error", 503),
        (1, "network is unreachable", UnavailableError, "request_failed", None),
    ],
)
def test_failed_lookup_preserves_sdk_classification_and_cause(
    monkeypatch, exit_code, stderr, error_type, reason, status
):
    private_text = "private upstream text"
    failure = subprocess.CalledProcessError(
        exit_code, ["gh", "api", "user"], stderr=f"{private_text}: {stderr}".encode()
    )
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", Mock(side_effect=failure))

    with pytest.raises(error_type) as caught:
        get_username("example.test")

    assert caught.value.__cause__ is failure
    error = document(caught.value)
    assert error["backend"]["reason"] == reason
    assert error["backend"].get("metadata") == ({"httpStatus": status} if status is not None else None)
    assert "outcome" not in error
    assert private_text not in str(error)


def test_missing_gh_keeps_the_original_filesystem_error(monkeypatch):
    failure = FileNotFoundError("gh is not installed")
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", Mock(side_effect=failure))
    with pytest.raises(FileNotFoundError) as caught:
        get_username()
    assert caught.value is failure


@pytest.mark.parametrize("response", [b"", b" \n", b"\xff"])
def test_invalid_response_does_not_claim_the_user_is_unauthenticated(monkeypatch, response):
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", Mock(return_value=response))
    with pytest.raises(UnavailableError) as caught:
        get_username()
    assert document(caught.value)["backend"]["reason"] == "invalid_response"


def test_success_preserves_the_selected_host_and_existing_credential_environment(monkeypatch):
    monkeypatch.setenv("GH_CONFIG_DIR", "/configured/gh")
    command = Mock(return_value=b"Alice\n")
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", command)

    assert get_username("example.test") == "Alice"
    assert command.call_args.kwargs["env"]["GH_HOST"] == "example.test"
    assert command.call_args.kwargs["env"]["GH_CONFIG_DIR"] == "/configured/gh"
