"""One presentation of operation errors for every CSP client."""

from csp_sdk.errors._base import OperationError
from csp_sdk.errors._codes import ACTION_TEXT


def describe(error: OperationError) -> str:
    """Render what failed, its bounded context, and the next step for people."""
    lines = [f"{error.code}: {error.message}"]
    if error.reason is not None:
        lines.append(f"  reason: {error.reason}")
    if error.resource is not None:
        lines.append(f"  resource: {error.resource.kind}" + (f" {error.resource.path}" if error.resource.path else ""))
    if error.details.parameter is not None:
        lines.append(f"  parameter: {error.details.parameter}")
    if error.backend is not None:
        facts = ", ".join(f"{key}={value}" for key, value in sorted((error.backend.metadata or {}).items()))
        lines.append(f"  {error.backend.namespace}: {error.backend.reason}" + (f" ({facts})" if facts else ""))
    if error.details.diagnostic_id is not None:
        lines.append(f"  diagnostic: {error.details.diagnostic_id}")
    wait = f"Minimum retry delay is {error.retry_after} seconds. " if error.retry_after is not None else ""
    lines.append(f"  next: {wait}{ACTION_TEXT[error.action]}")
    return "\n".join(lines)


def document(error: OperationError) -> dict:
    """Return the machine-readable form clients print for JSON output."""
    return {"code": str(error.code), "action": str(error.action), "message": error.message, **error.public_data()}
