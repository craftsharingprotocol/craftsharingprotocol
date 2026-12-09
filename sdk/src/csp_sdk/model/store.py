"""Portable store metadata validation bound to a caller-selected canonical identity."""

from typing import Annotated

from pydantic import Field, ValidationError

from csp_sdk.errors import OperationError, ResourceKind
from csp_sdk.model._metadata import Name, Schema, StoreUriText, Tags, Versioned
from csp_sdk.model.documents import canonical_json, load
from csp_sdk.model.errors import CspError, InvalidDataError, about
from csp_sdk.model.identity import StoreIdentity, StoreUri, UserUri, exact_store
from csp_sdk.model.revision import digest
from csp_sdk.model.spec_version import require_spec_version

STORE_DIR = ".csp_store"
ROOT = STORE_DIR + "/"
STORE_METADATA_FILENAME = "csp_store.json"
STORE_README_FILENAME = "README.md"
CRAFTS_DIR = "crafts"
REVISIONS_DIR = "revisions"


class _Curator(Schema):
    uri: UserUri
    name: str | None = None
    email: Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+$")] | None = None
    url: Annotated[str, Field(pattern=r"^https://[^/\s]+.*$")] | None = None


class _Store(Versioned):
    uri: StoreUriText
    name: Name
    description: str
    guidelines: str
    tags: Tags
    curator: _Curator


def store_metadata_digest(raw: bytes) -> str:
    """Hash canonical JSON values of validated metadata, excluding the document version."""
    document = load(raw, STORE_METADATA_FILENAME)
    canonical = canonical_json({key: value for key, value in document.items() if key != "csp_spec"})
    return digest(canonical)


@about(ResourceKind.STORE)
def store_metadata_uri(raw: bytes) -> StoreUri:
    """Validate store metadata and return its declared location."""
    data = load(raw, STORE_METADATA_FILENAME)
    require_spec_version(data, STORE_METADATA_FILENAME)
    try:
        schema = _Store.model_validate(data)
        identity = StoreUri(schema.uri)
        if str(exact_store(identity)) != data["uri"]:
            raise ValueError("store metadata must use the canonical URI")
    except (ValidationError, ValueError, CspError, OperationError) as exc:
        raise InvalidDataError(STORE_METADATA_FILENAME, str(exc)) from exc
    return identity


@about(ResourceKind.STORE)
def validate_store(raw: bytes, expected: StoreUri, *, store_identity: StoreIdentity = exact_store) -> None:
    """Require valid store metadata at the expected store location."""
    identity = store_metadata_uri(raw)
    try:
        if store_identity(identity) != store_identity(expected):
            raise ValueError("canonical store identity differs from requested store")
    except (ValueError, CspError, OperationError) as exc:
        raise InvalidDataError(STORE_METADATA_FILENAME, str(exc)) from exc
