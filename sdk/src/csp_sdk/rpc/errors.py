"""The RPC boundary for operation errors: the only place the error contract is enforced at runtime."""

import logging
import uuid
from collections.abc import Collection

from csp_sdk.errors import ClientError, CspErrorCode, ErrorDetails, OperationError, ResourceKind
from csp_sdk.errors._codes import ERROR_MESSAGES, ERROR_NAMES, ERROR_REASONS, RESTRICTED_FIELDS

INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
NUMBERS = {name: number for number, name in ERROR_NAMES.items()}
_ATTRIBUTES = {
    "reason": "reason",
    "resource": "resource",
    "parameter": "parameter",
    "retry_after": "retry_after",
    "default_revision_digest": "default_revision_digest",
}


class ContractViolationError(AssertionError):
    """A backend raised an error that the error contract or its method does not allow."""


def violations(error: OperationError) -> list[str]:
    """Name the detail fields that break the contract for this error."""
    details = error.details
    found = []
    if details.reason is not None and details.reason not in ERROR_REASONS.get(error.code, frozenset()):
        found.append("reason")
    if details.resource is not None and details.resource.kind not in set(ResourceKind):
        found.append("resource")
    for field, codes in RESTRICTED_FIELDS.items():
        if getattr(details, _ATTRIBUTES[field]) is not None and error.code not in codes:
            found.append(field)
    return found


def conform(error: OperationError, *, strict: bool, fallback_diagnostic_id: str | None = None) -> ErrorDetails:
    """Return details safe to send.

    Strict callers such as conformance suites raise on a violation. Otherwise the
    offending fields are dropped and logged, so the client keeps the actionable code.
    """
    found = violations(error)
    if not found:
        return error.details
    if strict:
        raise ContractViolationError(f"{error.code} must not carry {', '.join(found)}")
    diagnostic = error.details.diagnostic_id or fallback_diagnostic_id or uuid.uuid4().hex
    logging.getLogger(__name__).warning("invalid %s on %s error %s", ", ".join(found), error.code, diagnostic)
    update: dict[str, object] = {_ATTRIBUTES[name]: None for name in found}
    return error.details.model_copy(update=update | {"diagnostic_id": diagnostic})


def encode(
    error: OperationError,
    *,
    strict: bool = False,
    allowed: Collection[int] | None = None,
    fallback_diagnostic_id: str | None = None,
) -> tuple[int, str, dict | None]:
    """Map an operation error to a JSON-RPC code, message, and bounded data.

    An error the boundary cannot send, a client error or a code outside ``allowed``,
    becomes an internal error that is logged under a diagnostic_id, or raises when strict.
    A shared failure may supply a fallback ID for diagnostics emitted during encoding.
    """
    number = INVALID_PARAMS if error.code == CspErrorCode.INVALID_PARAMETER else NUMBERS.get(error.code)
    if isinstance(error, ClientError) or number is None or (allowed is not None and number not in allowed):
        if strict:
            raise ContractViolationError(f"{error.code} cannot cross this RPC boundary")
        diagnostic = error.details.diagnostic_id or fallback_diagnostic_id or uuid.uuid4().hex
        logging.getLogger(__name__).warning("withheld %s error %s", error.code, diagnostic)
        return INTERNAL_ERROR, "Internal error", {"diagnostic_id": diagnostic}
    data = conform(error, strict=strict, fallback_diagnostic_id=fallback_diagnostic_id).public()
    if number == INVALID_PARAMS:
        return INVALID_PARAMS, "Invalid params", {"reason": "invalid_value"} | data
    return number, ERROR_MESSAGES[number], data or None


def encode_object(error: OperationError, *, strict: bool = False) -> dict:
    """Encode an error as a JSON-RPC error object."""
    code, message, data = encode(error, strict=strict)
    return {"code": code, "message": message} | ({"data": data} if data else {})
