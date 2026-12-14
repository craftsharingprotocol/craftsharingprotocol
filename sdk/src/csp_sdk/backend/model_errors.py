"""Choose the operation error for a model failure by the direction its data travelled."""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from pydantic import ValidationError

from csp_sdk.errors import CspErrorCode, ErrorDetails, OperationError
from csp_sdk.errors import UnsupportedSpecVersionError as UnsupportedStoredVersionError
from csp_sdk.model.errors import CspError, PublicationPolicyError, UnsupportedSpecVersionError

_REASON = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MESSAGES = {
    CspErrorCode.INVALID_STORED_DATA: "stored data failed validation",
    CspErrorCode.INVALID_SUBMISSION: "submitted content failed validation",
}
_POLICY_MESSAGE = "publication policy rejected content"
_MAX_DETAIL = 300


def _operation(code: CspErrorCode, error: CspError, message: str, parameter: str | None = None) -> OperationError:
    """Keep the model's located text out of the message; it remains available as the cause."""
    reason = error.code if _REASON.fullmatch(error.code) else None
    details = ErrorDetails(reason=reason, resource=error.resource, parameter=parameter)
    return OperationError.from_code(code, message, details=details)


def _validation(error: CspError) -> ValidationError | None:
    """Find the schema failure behind a model error, if it came from one."""
    cause: BaseException | None = error.__cause__
    while cause is not None:
        if isinstance(cause, ValidationError):
            return cause
        cause = cause.__cause__
    return None


def _submitted_detail(error: CspError) -> tuple[str, str | None]:
    """Name the failing field and rule without echoing the submitted values.

    The submitter already holds this content, so unlike stored data its field
    names are safe to report; the values themselves stay out of the message.
    """
    validation = _validation(error)
    if validation is not None:
        entries = validation.errors(include_input=False, include_url=False, include_context=False)[:5]
        located = "; ".join(
            f"{'.'.join(str(part) for part in entry['loc']) or error.path}: {entry['msg']}" for entry in entries
        )
        first = entries[0]["loc"] if entries else ()
        parameter = "/" + "/".join(str(part) for part in first) if first else None
        return f"{error.path}: {located}" if error.path else located, parameter
    if error.detail and "\n" not in error.detail and len(error.detail) <= _MAX_DETAIL:
        return f"{error.path}: {error.detail}" if error.path else error.detail, None
    return "", None


def stored(error: CspError) -> OperationError:
    """Report persisted data that failed validation, keeping its model reason and resource."""
    if isinstance(error, UnsupportedSpecVersionError):
        return UnsupportedStoredVersionError(
            "stored resource declares an unsupported CSP version", resource=error.resource
        )
    return _operation(CspErrorCode.INVALID_STORED_DATA, error, _MESSAGES[CspErrorCode.INVALID_STORED_DATA])


def submitted(error: CspError) -> OperationError:
    """Report submitted content that failed validation or the destination publication policy."""
    message = (
        _POLICY_MESSAGE if isinstance(error, PublicationPolicyError) else _MESSAGES[CspErrorCode.INVALID_SUBMISSION]
    )
    # Policy rejections can name local-only paths, so they keep the generic message.
    detail, parameter = ("", None) if isinstance(error, PublicationPolicyError) else _submitted_detail(error)
    if detail:
        message = f"{message}: {detail}"
    return _operation(CspErrorCode.INVALID_SUBMISSION, error, message, parameter)


@contextmanager
def stored_data() -> Iterator[None]:
    """Expose invalid persisted resources through the portable stored-data error."""
    try:
        yield
    except CspError as exc:
        raise stored(exc) from exc


@contextmanager
def submission() -> Iterator[None]:
    """Expose invalid submitted content through the portable submission error."""
    try:
        yield
    except CspError as exc:
        raise submitted(exc) from exc


@contextmanager
def confirmed_rejection() -> Iterator[None]:
    """Classify failures in a phase that cannot change authoritative store state.

    Keep storage commits outside this context. A publication policy rejection becomes
    ``InvalidSubmission``; operation errors keep their meaning.
    """
    try:
        yield
    except PublicationPolicyError as exc:
        raise submitted(exc) from exc
