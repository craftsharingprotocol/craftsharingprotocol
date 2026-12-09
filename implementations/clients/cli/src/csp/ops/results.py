"""Public API result contracts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

from csp_sdk.errors import OperationError, describe, document
from csp_sdk.model.identity import StoreUri
from pydantic import BaseModel, InstanceOf, PlainSerializer, WithJsonSchema

RETRY_NOTE = "The change may or may not have been applied. Retry with the identical request and the same account."


@contextmanager
def mutation_attempt(attempted: str | None = None, *, guidance: str = RETRY_NOTE) -> Iterator[None]:
    """Tell the caller that a retryable mutation failure may have changed the store.

    *attempted* names the request that may have been applied.
    """
    try:
        yield
    except OperationError as exc:
        if exc.retryable:
            exc.add_note(f"Attempted: {attempted}. {guidance}" if attempted else guidance)
        raise


def error_notes(error: Exception | str) -> list[str]:
    """Return the recovery notes attached to an SDK error."""
    return list(getattr(error, "__notes__", ())) if isinstance(error, OperationError) else []


def error_document(error: Exception | str) -> dict | str:
    """Serialize an SDK error, a structured workspace refusal, or a local diagnostic."""
    from csp.workspace.providers.workspace_upgrade_fs import WorkspaceVersionError

    if isinstance(error, OperationError):
        return document(error)
    return error.document() if isinstance(error, WorkspaceVersionError) else str(error)


def error_text(error: Exception | str) -> str:
    """Render SDK recovery details or local diagnostic text."""
    return describe(error) if isinstance(error, OperationError) else str(error)


# Exceptions enter reports as Python objects and have no JSON input representation.
ReportError = Annotated[
    InstanceOf[Exception], PlainSerializer(error_document), WithJsonSchema({"not": {}}, mode="validation")
]


@dataclass(frozen=True)
class BackendFailure:
    """An SDK operation error attributed to its configured backend and optional store."""

    server: str
    error: OperationError
    store: StoreUri | None = None

    def document(self) -> dict:
        """Return backend context with the SDK's complete error document."""
        value = {"server": self.server, "error": document(self.error)}
        if self.store is not None:
            value["store"] = str(self.store)
        return value


class OpResult(BaseModel):
    """Base contract for a completed operation."""

    success: bool
    message: str = ""
