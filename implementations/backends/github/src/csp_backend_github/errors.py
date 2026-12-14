"""GitHub reasons reported in error.data.backend. Clients display them and never branch on them."""

import re
from enum import StrEnum

from csp_sdk.errors import BackendDetail

NAMESPACE = "github"
_SUFFIX_STATUS = re.compile(r"\(HTTP (\d{3})\)")
_STATUS = re.compile(r"HTTP (\d{3})")


class RefUpdateRejectedError(Exception):
    """A ref update was confirmed rejected and can be revalidated for contention."""


class GitHubReason(StrEnum):
    """Why the GitHub backend could not complete a request."""

    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    CREDENTIAL_REJECTED = "credential_rejected"
    RATE_LIMITED = "rate_limited"
    SSO_AUTHORIZATION_REQUIRED = "sso_authorization_required"
    INSUFFICIENT_SCOPE = "insufficient_scope"
    HTTP_ERROR = "http_error"
    REQUEST_FAILED = "request_failed"
    HISTORY_REFS_CHANGED = "history_refs_changed"
    HISTORY_SHARED_BLOBS = "history_shared_blobs"
    HISTORY_PUSH_REJECTED = "history_push_rejected"
    INVALID_RESPONSE = "invalid_response"
    PERSONAL_REQUIRES_INDIVIDUAL_OWNER = "personal_requires_individual_owner"
    SHARED_REQUIRES_ORG_WITHOUT_BASE_ACCESS = "shared_requires_org_without_base_access"
    STORE_SETTINGS_NOT_CONFIRMED = "store_settings_not_confirmed"
    REPOSITORY_WITHOUT_STORE = "repository_without_store"
    PUBLIC_REQUIRES_GITHUB_COM = "public_requires_github_com"
    STORE_SEARCH_INDEX_INCOMPLETE = "store_search_index_incomplete"


def detail(reason: GitHubReason, **metadata: bool | int | str) -> BackendDetail:
    """Describe a GitHub failure with bounded metadata only."""
    return BackendDetail(namespace=NAMESPACE, reason=reason, metadata=metadata or None)


def http_status(stderr: str) -> int | None:
    """Return the HTTP status gh reports, without keeping its message text.

    gh appends the status to the upstream message, which may itself mention a status.
    """
    matches = _SUFFIX_STATUS.findall(stderr) or _STATUS.findall(stderr)
    return int(matches[-1]) if matches else None


def forbidden_reason(message: str) -> GitHubReason | None:
    """Classify a refusal from the fixed phrases GitHub uses, never echoing them."""
    text = message.lower()
    if "rate limit" in text:
        return GitHubReason.RATE_LIMITED
    if "saml" in text or "single sign-on" in text:
        return GitHubReason.SSO_AUTHORIZATION_REQUIRED
    if "scope" in text or "not accessible by" in text:
        return GitHubReason.INSUFFICIENT_SCOPE
    return None
