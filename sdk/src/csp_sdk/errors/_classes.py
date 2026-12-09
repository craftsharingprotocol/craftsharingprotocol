"""Generated operation error classes. See README.md to regenerate."""

from typing import Literal

from csp_sdk.errors._base import ClientError, OperationError
from csp_sdk.errors._codes import CspErrorCode, ErrorReason
from csp_sdk.errors._details import BackendDetail, Resource

InvalidSubmissionReason = Literal[
    ErrorReason.INVALID_DATA,
    ErrorReason.UNSUPPORTED_SPEC_VERSION,
    ErrorReason.INVALID_DOCUMENT,
    ErrorReason.MISSING_FILE,
    ErrorReason.MANIFEST_DIGEST_MISMATCH,
    ErrorReason.MEMBERSHIP_MISMATCH,
    ErrorReason.FILE_MISMATCH,
    ErrorReason.LOCAL_DATA,
    ErrorReason.AUDIENCE_MISMATCH,
]

InvalidStoredDataReason = Literal[
    ErrorReason.INVALID_DATA,
    ErrorReason.INVALID_DOCUMENT,
    ErrorReason.MISSING_FILE,
    ErrorReason.MANIFEST_DIGEST_MISMATCH,
    ErrorReason.MEMBERSHIP_MISMATCH,
    ErrorReason.FILE_MISMATCH,
]

UnavailableReason = Literal[ErrorReason.AUTHENTICATION_CHANGED]

UnauthenticatedReason = Literal[ErrorReason.AUTHENTICATION_CHANGED]

InvalidParameterReason = Literal[
    ErrorReason.NAMED_PARAMETERS_REQUIRED,
    ErrorReason.REQUIRED,
    ErrorReason.UNKNOWN_PARAMETER,
    ErrorReason.NULL_NOT_ALLOWED,
    ErrorReason.EXPECTED_STRING,
    ErrorReason.EXPECTED_INTEGER,
    ErrorReason.EXPECTED_BOOLEAN,
    ErrorReason.EXPECTED_ARRAY,
    ErrorReason.EXPECTED_OBJECT,
    ErrorReason.INVALID_CHOICE,
    ErrorReason.OUT_OF_RANGE,
    ErrorReason.REQUEST_TOO_LARGE,
    ErrorReason.INVALID_VALUE,
    ErrorReason.INVALID_DIGEST,
    ErrorReason.INVALID_USER_URI,
    ErrorReason.INVALID_CRAFT_URI,
    ErrorReason.INVALID_STORE_URI,
    ErrorReason.BACKEND_SCOPE_MISMATCH,
    ErrorReason.DEFAULT_REVISION_DELETION,
    ErrorReason.CRAFT_URI_REVISION_REQUIRED,
    ErrorReason.REVISION_NOT_ALLOWED,
    ErrorReason.SOURCE_REVISION_REQUIRED,
    ErrorReason.SOURCE_IDENTITY_MISMATCH,
    ErrorReason.SOURCE_STORE_MISMATCH,
    ErrorReason.DUPLICATE_STORE_URIS,
    ErrorReason.INVALID_PATH,
    ErrorReason.INVALID_FILE_PATHS,
    ErrorReason.NOT_IN_REVISION,
    ErrorReason.RESPONSE_FORM_UNAVAILABLE,
    ErrorReason.CONTENT_ENCODING_REQUIRED,
    ErrorReason.INVALID_BASE64,
    ErrorReason.INVALID_TEXT_ENCODING,
    ErrorReason.INVALID_QUERY,
    ErrorReason.QUERY_CASEFOLD_TOO_LONG,
    ErrorReason.INVALID_CURSOR,
    ErrorReason.CURSOR_EXPIRED,
]

UnsupportedSchemeReason = Literal[ErrorReason.BACKEND_SCOPE_MISMATCH]


class NotFoundError(OperationError):
    """Requested resource is absent or unavailable to this caller."""

    code = CspErrorCode.NOT_FOUND

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class AlreadyExistsError(OperationError):
    """The identity is already reserved, or a permanent record already exists."""

    code = CspErrorCode.ALREADY_EXISTS

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class PermissionDeniedError(OperationError):
    """The authenticated caller is not authorized for the operation."""

    code = CspErrorCode.PERMISSION_DENIED

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class ReadOnlyError(OperationError):
    """The store does not accept mutations."""

    code = CspErrorCode.READ_ONLY

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class UnsupportedSpecVersionError(OperationError):
    """The CSP specification version is unsupported."""

    code = CspErrorCode.UNSUPPORTED_SPEC_VERSION

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class InvalidSubmissionError(OperationError):
    """Submitted content violates format, integrity, or the destination publication policy."""

    code = CspErrorCode.INVALID_SUBMISSION

    def __init__(
        self,
        message: str,
        *,
        reason: InvalidSubmissionReason | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, resource=resource, backend=backend)


class PreconditionFailedError(OperationError):
    """The reviewed resource state no longer satisfies the operation precondition."""

    code = CspErrorCode.PRECONDITION_FAILED

    def __init__(
        self,
        message: str,
        *,
        parameter: str | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, parameter=parameter, resource=resource, backend=backend)


class InvalidStoredDataError(OperationError):
    """Persisted content or metadata cannot be validated."""

    code = CspErrorCode.INVALID_STORED_DATA

    def __init__(
        self,
        message: str,
        *,
        reason: InvalidStoredDataReason | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, resource=resource, backend=backend)


class UnavailableError(OperationError):
    """The backend or a required dependency cannot complete the operation at present."""

    code = CspErrorCode.UNAVAILABLE

    def __init__(
        self,
        message: str,
        *,
        reason: UnavailableReason | None = None,
        retry_after: int | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, retry_after=retry_after, resource=resource, backend=backend)


class UnauthenticatedError(OperationError):
    """The caller has no valid authentication."""

    code = CspErrorCode.UNAUTHENTICATED

    def __init__(
        self,
        message: str,
        *,
        reason: UnauthenticatedReason | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, resource=resource, backend=backend)


class DeletedError(OperationError):
    """The Craft or revision was deleted. Its identity stays reserved and cannot be reused."""

    code = CspErrorCode.DELETED

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class RevokedError(OperationError):
    """An unpinned fetch selected the Craft's revoked default revision."""

    code = CspErrorCode.REVOKED

    def __init__(
        self,
        message: str,
        *,
        default_revision_digest: str | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, default_revision_digest=default_revision_digest, resource=resource, backend=backend)


class InvalidParameterError(OperationError):
    """Missing, unknown, wrongly typed, or invalid parameters. error.data.reason refines actionable rejections."""

    code = CspErrorCode.INVALID_PARAMETER

    def __init__(
        self,
        message: str,
        *,
        reason: InvalidParameterReason | None = None,
        parameter: str | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, parameter=parameter, resource=resource, backend=backend)


class UnsupportedSchemeError(ClientError):
    """No trusted backend registration matches the requested URI scheme."""

    code = CspErrorCode.UNSUPPORTED_SCHEME

    def __init__(
        self,
        message: str,
        *,
        reason: UnsupportedSchemeReason | None = None,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, reason=reason, resource=resource, backend=backend)


class RemoteError(ClientError):
    """A valid remote error whose numeric code is not recognized by this client."""

    code = CspErrorCode.REMOTE_ERROR

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class TransportError(ClientError):
    """Backend process or connection failed."""

    code = CspErrorCode.TRANSPORT_ERROR

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class ProtocolError(ClientError):
    """The peer did not provide a recognized protocol response."""

    code = CspErrorCode.PROTOCOL_ERROR

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class UpstreamUnknownError(ClientError):
    """Upstream lifecycle state could not be verified."""

    code = CspErrorCode.UPSTREAM_UNKNOWN

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class UnsupportedRpcVersionError(ClientError):
    """The backend RPC binding version is unsupported."""

    code = CspErrorCode.UNSUPPORTED_RPC_VERSION

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)


class MissingRequiredMethodError(ClientError):
    """The backend does not advertise required client methods."""

    code = CspErrorCode.MISSING_REQUIRED_METHOD

    def __init__(
        self,
        message: str,
        *,
        resource: Resource | None = None,
        backend: BackendDetail | None = None,
    ) -> None:
        super().__init__(message, resource=resource, backend=backend)
