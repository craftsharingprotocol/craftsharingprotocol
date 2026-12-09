"""Operation errors identified by a protocol error name."""

from typing import ClassVar

from csp_sdk.errors._codes import ERROR_ACTIONS, RETRYABLE, CspErrorCode, ErrorAction
from csp_sdk.errors._details import BackendDetail, ErrorDetails, Resource

INTERNAL_ERROR = -32603


class OperationError(RuntimeError):
    """An operation failure identified by a protocol error name.

    Raise a generated subclass such as ``NotFoundError``; its signature admits only the
    reasons the contract allows for that error. ``from_code`` rebuilds an error by name.
    """

    code: ClassVar[CspErrorCode]
    _classes: ClassVar[dict[CspErrorCode, type["OperationError"]]] = {}

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if "code" in cls.__dict__:
            OperationError._classes[cls.code] = cls

    def __init__(  # noqa: PLR0913  The keywords mirror the public ErrorDetails fields.
        self,
        message: str,
        *,
        reason: str | None = None,
        parameter: str | None = None,
        retry_after: int | None = None,
        default_revision_digest: str | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
        details: ErrorDetails | None = None,
    ) -> None:
        if not hasattr(type(self), "code"):
            raise TypeError("raise a generated error class such as NotFoundError")
        super().__init__(message)
        self.message = message
        self.details = (
            details.model_copy()
            if details is not None
            else ErrorDetails(
                reason=reason,
                parameter=parameter,
                retry_after=retry_after,
                default_revision_digest=default_revision_digest,
                resource=resource,
                backend=backend,
            )
        )
        self.rpc_code: int | None = None
        self.remote_data: object = None

    @classmethod
    def from_code(cls, code: str, message: str, *, details: ErrorDetails | None = None) -> "OperationError":
        """Rebuild an error by name for decoders, without narrowing its details."""
        return _rebuild(OperationError._classes[CspErrorCode(code)], message, details)

    @property
    def action(self) -> ErrorAction:
        """Return the next step the contract assigns to this error."""
        return ERROR_ACTIONS[self.code]

    @property
    def retryable(self) -> bool:
        """Return whether a mutation may have been applied. Follow the operation's recovery rules.

        A final error means the request changed nothing.
        """
        return self.code in RETRYABLE or self.code == CspErrorCode.TRANSPORT_ERROR or self.rpc_code == INTERNAL_ERROR

    @property
    def reason(self) -> str | None:
        """Return the portable refinement of the error name."""
        return self.details.reason

    @property
    def resource(self) -> Resource | None:
        """Return the resource whose lookup or validation failed."""
        return self.details.resource

    @property
    def retry_after(self) -> int | None:
        """Return the seconds to wait before retrying an unavailable operation."""
        return self.details.retry_after

    @property
    def backend(self) -> BackendDetail | None:
        """Return backend-defined context for display and debugging."""
        return self.details.backend

    def public_data(self) -> dict:
        """Expose only bounded contract values, never backend diagnostic text."""
        return self.details.public()

    def __reduce__(self) -> tuple:
        """Preserve structured operation failures, including a backend's own subclass, across serialization."""
        return _rebuild, (type(self), self.message, None), self.__dict__


def _rebuild(cls: type[OperationError], message: str, details: ErrorDetails | None) -> OperationError:
    """Build an error of a known class without its narrowed constructor."""
    error = cls.__new__(cls)
    OperationError.__init__(error, message, details=details)
    return error


class ClientError(OperationError):
    """A failure detected by a client before or instead of a backend response. It never crosses RPC."""
