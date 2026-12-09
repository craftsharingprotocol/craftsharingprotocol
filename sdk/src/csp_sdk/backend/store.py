"""Shared validation for exact store submissions and metadata preconditions."""

from csp_sdk.backend.audience import StoreAudience
from csp_sdk.backend.contracts import StoreCreateResult, validate_browser_url
from csp_sdk.backend.model_errors import submission
from csp_sdk.errors import InvalidSubmissionError
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import DIGEST, StoreIdentity, StoreUri, exact_store, matches
from csp_sdk.model.store import store_metadata_digest, validate_store


def validate_store_create(
    result: StoreCreateResult,
    store: StoreUri,
    metadata: bytes,
    store_audience: StoreAudience,
    *,
    store_identity: StoreIdentity = exact_store,
) -> None:
    """Require the acknowledgement to match the submitted store and metadata."""
    validate_browser_url(result.browser_url, result.store_uri)
    if (
        store_identity(result.store_uri) != store_identity(store)
        or result.store_metadata_digest != store_metadata_digest(store_metadata_at(metadata, result.store_uri))
        or result.store_audience != store_audience
    ):
        raise InvalidDataError("stores/create", "store creation acknowledgement differs from submission")


def store_metadata_at(metadata: bytes, store: StoreUri) -> bytes:
    """Set the store location without changing the other metadata values."""
    document = load(metadata, "csp_store.json")
    if document["uri"] == str(store):
        return metadata
    return dump({**document, "uri": str(store)})


def store_submission(store: StoreUri, metadata: bytes, *, store_identity: StoreIdentity = exact_store) -> dict:
    """Validate submitted original bytes and return the unversioned RPC projection."""
    with submission():
        document = load(metadata, "csp_store.json")
        validate_store(metadata, store, store_identity=store_identity)
        store_metadata_digest(metadata)
    return {key: value for key, value in document.items() if key != "csp_spec"}


def reviewed_store(expected: str) -> None:
    """Require a full SHA-256 digest before invoking a metadata mutation."""
    try:
        matches(expected, DIGEST, "expected_store_metadata_digest")
    except InvalidDataError as exc:
        raise InvalidSubmissionError("expected_store_metadata_digest must be a full SHA-256 digest") from exc
