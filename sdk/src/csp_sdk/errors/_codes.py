"""Generated error definitions. See README.md to regenerate."""

from enum import StrEnum


class CspErrorCode(StrEnum):
    """Stable error names from the CSP error contract and SDK-local failures."""

    NOT_FOUND = "NotFound"
    ALREADY_EXISTS = "AlreadyExists"
    PERMISSION_DENIED = "PermissionDenied"
    READ_ONLY = "ReadOnly"
    UNSUPPORTED_SPEC_VERSION = "UnsupportedSpecVersion"
    INVALID_SUBMISSION = "InvalidSubmission"
    PRECONDITION_FAILED = "PreconditionFailed"
    INVALID_STORED_DATA = "InvalidStoredData"
    UNAVAILABLE = "Unavailable"
    UNAUTHENTICATED = "Unauthenticated"
    DELETED = "Deleted"
    REVOKED = "Revoked"
    INVALID_PARAMETER = "InvalidParameter"
    UNSUPPORTED_SCHEME = "UnsupportedScheme"
    REMOTE_ERROR = "RemoteError"
    TRANSPORT_ERROR = "TransportError"
    PROTOCOL_ERROR = "ProtocolError"
    UPSTREAM_UNKNOWN = "UpstreamUnknown"
    UNSUPPORTED_RPC_VERSION = "UnsupportedRpcVersion"
    MISSING_REQUIRED_METHOD = "MissingRequiredMethod"


class ErrorAction(StrEnum):
    """The next step a client should take after an error."""

    FIX_REQUEST = "fix_request"
    INSPECT_EXISTING = "inspect_existing"
    CHECK_RESOURCE = "check_resource"
    REAUTHENTICATE = "reauthenticate"
    REQUEST_ACCESS = "request_access"
    CHOOSE_DESTINATION = "choose_destination"
    REFRESH_STATE = "refresh_state"
    RETRY_LATER = "retry_later"
    REPAIR_STORE = "repair_store"
    UPGRADE = "upgrade"
    CONFIGURE_BACKEND = "configure_backend"
    CONTACT_OPERATOR = "contact_operator"
    DISCARD = "discard"


class ErrorReason(StrEnum):
    """Catalogued portable refinements of error codes."""

    NAMED_PARAMETERS_REQUIRED = "named_parameters_required"
    REQUIRED = "required"
    UNKNOWN_PARAMETER = "unknown_parameter"
    NULL_NOT_ALLOWED = "null_not_allowed"
    EXPECTED_STRING = "expected_string"
    EXPECTED_INTEGER = "expected_integer"
    EXPECTED_BOOLEAN = "expected_boolean"
    EXPECTED_ARRAY = "expected_array"
    EXPECTED_OBJECT = "expected_object"
    INVALID_CHOICE = "invalid_choice"
    OUT_OF_RANGE = "out_of_range"
    REQUEST_TOO_LARGE = "request_too_large"
    INVALID_VALUE = "invalid_value"
    INVALID_DIGEST = "invalid_digest"
    INVALID_USER_URI = "invalid_user_uri"
    INVALID_CRAFT_URI = "invalid_craft_uri"
    INVALID_STORE_URI = "invalid_store_uri"
    BACKEND_SCOPE_MISMATCH = "backend_scope_mismatch"
    DEFAULT_REVISION_DELETION = "default_revision_deletion"
    CRAFT_URI_REVISION_REQUIRED = "craft_uri_revision_required"
    REVISION_NOT_ALLOWED = "revision_not_allowed"
    SOURCE_REVISION_REQUIRED = "source_revision_required"
    SOURCE_IDENTITY_MISMATCH = "source_identity_mismatch"
    SOURCE_STORE_MISMATCH = "source_store_mismatch"
    DUPLICATE_STORE_URIS = "duplicate_store_uris"
    INVALID_PATH = "invalid_path"
    INVALID_FILE_PATHS = "invalid_file_paths"
    NOT_IN_REVISION = "not_in_revision"
    RESPONSE_FORM_UNAVAILABLE = "response_form_unavailable"
    CONTENT_ENCODING_REQUIRED = "content_encoding_required"
    INVALID_BASE64 = "invalid_base64"
    INVALID_TEXT_ENCODING = "invalid_text_encoding"
    INVALID_QUERY = "invalid_query"
    QUERY_CASEFOLD_TOO_LONG = "query_casefold_too_long"
    INVALID_CURSOR = "invalid_cursor"
    CURSOR_EXPIRED = "cursor_expired"
    AUTHENTICATION_CHANGED = "authentication_changed"
    INVALID_DATA = "invalid_data"
    UNSUPPORTED_SPEC_VERSION = "unsupported_spec_version"
    INVALID_DOCUMENT = "invalid_document"
    MISSING_FILE = "missing_file"
    MANIFEST_DIGEST_MISMATCH = "manifest_digest_mismatch"
    MEMBERSHIP_MISMATCH = "membership_mismatch"
    FILE_MISMATCH = "file_mismatch"
    LOCAL_DATA = "local_data"
    AUDIENCE_MISMATCH = "audience_mismatch"


class ResourceKind(StrEnum):
    """Portable CSP resources identified by errors."""

    STORE = "store"
    CRAFT = "craft"
    REVISION = "revision"
    FILE = "file"
    CRAFT_INDEX = "craft_index"
    CRAFT_MANIFEST = "craft_manifest"
    CRAFT_METADATA = "craft_metadata"


CLIENT_ERRORS: frozenset[CspErrorCode] = frozenset(
    {
        CspErrorCode.UNSUPPORTED_SCHEME,
        CspErrorCode.REMOTE_ERROR,
        CspErrorCode.TRANSPORT_ERROR,
        CspErrorCode.PROTOCOL_ERROR,
        CspErrorCode.UPSTREAM_UNKNOWN,
        CspErrorCode.UNSUPPORTED_RPC_VERSION,
        CspErrorCode.MISSING_REQUIRED_METHOD,
    }
)

ERROR_ACTIONS: dict[CspErrorCode, ErrorAction] = {
    CspErrorCode.NOT_FOUND: ErrorAction.CHECK_RESOURCE,
    CspErrorCode.ALREADY_EXISTS: ErrorAction.INSPECT_EXISTING,
    CspErrorCode.PERMISSION_DENIED: ErrorAction.REQUEST_ACCESS,
    CspErrorCode.READ_ONLY: ErrorAction.CHOOSE_DESTINATION,
    CspErrorCode.UNSUPPORTED_SPEC_VERSION: ErrorAction.UPGRADE,
    CspErrorCode.INVALID_SUBMISSION: ErrorAction.FIX_REQUEST,
    CspErrorCode.PRECONDITION_FAILED: ErrorAction.REFRESH_STATE,
    CspErrorCode.INVALID_STORED_DATA: ErrorAction.REPAIR_STORE,
    CspErrorCode.UNAVAILABLE: ErrorAction.RETRY_LATER,
    CspErrorCode.UNAUTHENTICATED: ErrorAction.REAUTHENTICATE,
    CspErrorCode.DELETED: ErrorAction.DISCARD,
    CspErrorCode.REVOKED: ErrorAction.FIX_REQUEST,
    CspErrorCode.INVALID_PARAMETER: ErrorAction.FIX_REQUEST,
    CspErrorCode.UNSUPPORTED_SCHEME: ErrorAction.CONFIGURE_BACKEND,
    CspErrorCode.REMOTE_ERROR: ErrorAction.CONTACT_OPERATOR,
    CspErrorCode.TRANSPORT_ERROR: ErrorAction.RETRY_LATER,
    CspErrorCode.PROTOCOL_ERROR: ErrorAction.UPGRADE,
    CspErrorCode.UPSTREAM_UNKNOWN: ErrorAction.RETRY_LATER,
    CspErrorCode.UNSUPPORTED_RPC_VERSION: ErrorAction.UPGRADE,
    CspErrorCode.MISSING_REQUIRED_METHOD: ErrorAction.UPGRADE,
}

JSONRPC_ACTIONS: dict[int, ErrorAction] = {
    -32700: ErrorAction.FIX_REQUEST,
    -32600: ErrorAction.FIX_REQUEST,
    -32601: ErrorAction.UPGRADE,
    -32602: ErrorAction.FIX_REQUEST,
    -32603: ErrorAction.CONTACT_OPERATOR,
}

ACTION_TEXT: dict[ErrorAction, str] = {
    ErrorAction.FIX_REQUEST: "Correct the request before sending it again.",
    ErrorAction.INSPECT_EXISTING: "Inspect the existing resource or record before deciding what to do next.",
    ErrorAction.CHECK_RESOURCE: "Check the address and the caller's access to it.",
    ErrorAction.REAUTHENTICATE: "Sign in again, then retry.",
    ErrorAction.REQUEST_ACCESS: "Obtain the required permission or use another account.",
    ErrorAction.CHOOSE_DESTINATION: "Use a different, writable destination.",
    ErrorAction.REFRESH_STATE: "Fetch the current state and review it before resubmitting.",
    ErrorAction.RETRY_LATER: "Follow the operation's recovery rules.",
    ErrorAction.REPAIR_STORE: "Inspect and repair the stored data.",
    ErrorAction.UPGRADE: "Use tooling that supports this version or method set.",
    ErrorAction.CONFIGURE_BACKEND: "Install or select a trusted backend registration for the address.",
    ErrorAction.CONTACT_OPERATOR: "Report the failure to the backend operator, with diagnostic_id when present.",
    ErrorAction.DISCARD: "Stop using the resource and discard any held copy.",
}

ERROR_REASONS: dict[CspErrorCode, frozenset[ErrorReason]] = {
    CspErrorCode.INVALID_SUBMISSION: frozenset(
        {
            ErrorReason.INVALID_DATA,
            ErrorReason.UNSUPPORTED_SPEC_VERSION,
            ErrorReason.INVALID_DOCUMENT,
            ErrorReason.MISSING_FILE,
            ErrorReason.MANIFEST_DIGEST_MISMATCH,
            ErrorReason.MEMBERSHIP_MISMATCH,
            ErrorReason.FILE_MISMATCH,
            ErrorReason.LOCAL_DATA,
            ErrorReason.AUDIENCE_MISMATCH,
        }
    ),
    CspErrorCode.INVALID_STORED_DATA: frozenset(
        {
            ErrorReason.INVALID_DATA,
            ErrorReason.INVALID_DOCUMENT,
            ErrorReason.MISSING_FILE,
            ErrorReason.MANIFEST_DIGEST_MISMATCH,
            ErrorReason.MEMBERSHIP_MISMATCH,
            ErrorReason.FILE_MISMATCH,
        }
    ),
    CspErrorCode.UNAVAILABLE: frozenset(
        {
            ErrorReason.AUTHENTICATION_CHANGED,
        }
    ),
    CspErrorCode.UNAUTHENTICATED: frozenset(
        {
            ErrorReason.AUTHENTICATION_CHANGED,
        }
    ),
    CspErrorCode.INVALID_PARAMETER: frozenset(
        {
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
        }
    ),
    CspErrorCode.UNSUPPORTED_SCHEME: frozenset(
        {
            ErrorReason.BACKEND_SCOPE_MISMATCH,
        }
    ),
}

RESTRICTED_FIELDS: dict[str, frozenset[CspErrorCode]] = {
    "parameter": frozenset({CspErrorCode.PRECONDITION_FAILED, CspErrorCode.INVALID_PARAMETER}),
    "retry_after": frozenset({CspErrorCode.UNAVAILABLE}),
    "default_revision_digest": frozenset({CspErrorCode.REVOKED}),
}

RETRYABLE: frozenset[CspErrorCode] = frozenset({CspErrorCode.UNAVAILABLE})

SEARCH_FAILURES: frozenset[CspErrorCode] = frozenset(
    {
        CspErrorCode.NOT_FOUND,
        CspErrorCode.PERMISSION_DENIED,
        CspErrorCode.INVALID_STORED_DATA,
        CspErrorCode.UNAVAILABLE,
    }
)

ERROR_NAMES: dict[int, str] = {
    1001: "NotFound",
    1002: "AlreadyExists",
    1003: "PermissionDenied",
    1004: "ReadOnly",
    1005: "UnsupportedSpecVersion",
    1006: "InvalidSubmission",
    1007: "PreconditionFailed",
    1008: "InvalidStoredData",
    1009: "Unavailable",
    1010: "Unauthenticated",
    1011: "Deleted",
    1012: "Revoked",
}

ERROR_MESSAGES: dict[int, str] = {
    1001: "not-found",
    1002: "already-exists",
    1003: "permission-denied",
    1004: "read-only",
    1005: "unsupported-spec-version",
    1006: "invalid-submission",
    1007: "precondition-failed",
    1008: "invalid-stored-data",
    1009: "unavailable",
    1010: "unauthenticated",
    1011: "deleted",
    1012: "revoked",
}

METHOD_ERRORS: dict[str, tuple[int, ...]] = {
    "rpc.discover": (),
    "auth/whoami": (1009, 1010),
    "stores/resolve": (1001, 1003, 1005, 1008, 1009, 1010),
    "stores/search": (1003, 1009, 1010),
    "crafts/search": (1003, 1008, 1009, 1010),
    "crafts/list": (1001, 1003, 1005, 1008, 1009, 1010),
    "crafts/fetch": (1001, 1003, 1005, 1008, 1009, 1010, 1011, 1012),
    "crafts/assets/fetch": (1001, 1003, 1005, 1008, 1009, 1010, 1011),
    "crafts/publish": (1001, 1002, 1003, 1004, 1005, 1006, 1008, 1009, 1010, 1011),
    "crafts/update": (1001, 1002, 1003, 1004, 1005, 1006, 1007, 1008, 1009, 1010, 1011),
    "crafts/deprecate": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "crafts/undeprecate": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "crafts/revisions/revoke": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "crafts/revisions/unrevoke": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "crafts/delete": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "crafts/revisions/delete": (1001, 1003, 1004, 1005, 1007, 1008, 1009, 1010, 1011),
    "stores/create": (1002, 1003, 1005, 1006, 1009, 1010),
    "stores/update": (1001, 1003, 1005, 1006, 1007, 1008, 1009, 1010),
}

READ_METHODS: frozenset[str] = frozenset(
    {
        "rpc.discover",
        "auth/whoami",
        "stores/resolve",
        "stores/search",
        "crafts/search",
        "crafts/list",
        "crafts/fetch",
        "crafts/assets/fetch",
    }
)

REPLAYABLE_METHODS: frozenset[str] = frozenset(
    {
        "crafts/publish",
        "crafts/update",
        "crafts/deprecate",
        "crafts/undeprecate",
        "crafts/revisions/revoke",
        "crafts/revisions/unrevoke",
        "crafts/delete",
        "crafts/revisions/delete",
        "stores/create",
        "stores/update",
    }
)
