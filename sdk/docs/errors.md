# SDK error codes

Portable wire errors, client errors, actions, and reasons are defined in the [error reference](../../specification/spec/protocol-errors.md).

## Python error classes

Each error name has one class in `csp_sdk.errors`. Client errors never cross the RPC boundary.

| Name | Python class | Client action | Meaning |
| --- | --- | --- | --- |
| `NotFound` | `NotFoundError` | `check_resource` | Requested resource is absent or unavailable to this caller. |
| `AlreadyExists` | `AlreadyExistsError` | `inspect_existing` | The identity is already reserved, or a permanent record already exists. |
| `PermissionDenied` | `PermissionDeniedError` | `request_access` | The authenticated caller is not authorized for the operation. |
| `ReadOnly` | `ReadOnlyError` | `choose_destination` | The store does not accept mutations. |
| `UnsupportedSpecVersion` | `UnsupportedSpecVersionError` | `upgrade` | The CSP specification version is unsupported. |
| `InvalidSubmission` | `InvalidSubmissionError` | `fix_request` | Submitted content violates format, integrity, or the destination publication policy. |
| `PreconditionFailed` | `PreconditionFailedError` | `refresh_state` | The reviewed resource state no longer satisfies the operation precondition. |
| `InvalidStoredData` | `InvalidStoredDataError` | `repair_store` | Persisted content or metadata cannot be validated. |
| `Unavailable` | `UnavailableError` | `retry_later` | The backend or a required dependency cannot complete the operation at present. |
| `Unauthenticated` | `UnauthenticatedError` | `reauthenticate` | The caller has no valid authentication. |
| `Deleted` | `DeletedError` | `discard` | The Craft or revision was deleted. Its identity stays reserved and cannot be reused. |
| `Revoked` | `RevokedError` | `fix_request` | An unpinned fetch selected the Craft's revoked default revision. |
| `InvalidParameter` | `InvalidParameterError` | `fix_request` | Missing, unknown, wrongly typed, or invalid parameters. error.data.reason refines actionable rejections. |
| `UnsupportedScheme` | `UnsupportedSchemeError` | `configure_backend` | No trusted backend registration matches the requested URI scheme. |
| `RemoteError` | `RemoteError` | `contact_operator` | A valid remote error whose numeric code is not recognized by this client. |
| `TransportError` | `TransportError` | `retry_later` | Backend process or connection failed. |
| `ProtocolError` | `ProtocolError` | `upgrade` | The peer did not provide a recognized protocol response. |
| `UpstreamUnknown` | `UpstreamUnknownError` | `retry_later` | Upstream lifecycle state could not be verified. |
| `UnsupportedRpcVersion` | `UnsupportedRpcVersionError` | `upgrade` | The backend RPC binding version is unsupported. |
| `MissingRequiredMethod` | `MissingRequiredMethodError` | `upgrade` | The backend does not advertise required client methods. |

## Python model exceptions

| Reason | Python exception |
| --- | --- |
| `invalid_data` | `InvalidDataError` |
| `invalid_document` | `InvalidDataError` |
| `missing_file` | `IntegrityError` |
| `manifest_digest_mismatch` | `IntegrityError` |
| `membership_mismatch` | `IntegrityError` |
| `file_mismatch` | `IntegrityError` |
| `local_data` | `PublicationPolicyError` |
| `audience_mismatch` | `PublicationPolicyError` |
