"""Portable store metadata contracts independent of client and backend implementations."""

import pytest

from csp_sdk.model.documents import dump
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.store import validate_store

STORE = StoreUri("csp+demo://example/store")


@pytest.fixture
def store_document() -> dict:
    """Provide fresh metadata for a third-party store scheme."""
    return {
        "csp_spec": "0.19.0",
        "uri": str(STORE),
        "name": "example",
        "description": "Shared operational knowledge",
        "guidelines": "Review before use",
        "tags": ["operations"],
        "curator": {"uri": "example.com/alice"},
    }


def test_store_accepts_registered_identity(store_document: dict) -> None:
    """Validate a non-GitHub store using only portable model dependencies."""
    validate_store(dump(store_document), STORE)


def test_store_rejects_different_identity(store_document: dict) -> None:
    """A valid document cannot substitute a different canonical store."""
    store_document["uri"] = "csp+demo://other/store"

    with pytest.raises(InvalidDataError, match="canonical store identity"):
        validate_store(dump(store_document), STORE)


@pytest.mark.parametrize(
    "alias", ["csp+file:/srv/crafts", "csp+file://localhost/srv/crafts", "csp+FILE:///srv/%63rafts"]
)
def test_file_metadata_accepts_alias_request(store_document: dict, alias: str) -> None:
    """Bind local alias requests to the canonical persisted store identity."""
    store_document["uri"] = "csp+file:///srv/crafts"
    validate_store(dump(store_document), StoreUri(alias))


@pytest.mark.parametrize(
    "alias", ["csp+file:/srv/crafts", "csp+file://localhost/srv/crafts", "csp+FILE:///srv/%63rafts"]
)
def test_file_metadata_rejects_persisted_alias(store_document: dict, alias: str) -> None:
    """Require one canonical URI in persisted file store metadata."""
    store_document["uri"] = alias
    with pytest.raises(InvalidDataError, match="canonical URI"):
        validate_store(dump(store_document), StoreUri(alias))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("unexpected", "value", id="unknown-member"),
        pytest.param("tags", [" surrounding-space"], id="invalid-tag"),
        pytest.param("curator", {"uri": "invalid"}, id="invalid-curator"),
        pytest.param("guidelines", None, id="explicit-null"),
    ],
)
def test_store_rejects_invalid_fields(store_document: dict, field: str, value: object) -> None:
    """Reject malformed portable metadata before a backend or client uses it."""
    store_document[field] = value

    with pytest.raises(InvalidDataError) as error:
        validate_store(dump(store_document), STORE)

    assert error.value.path == "csp_store.json"


def test_store_preserves_document_error_category() -> None:
    """Keep parsing failures identifiable without another schema-error wrapper."""
    with pytest.raises(InvalidDataError) as error:
        validate_store(b"{", STORE)

    assert error.value.code == "invalid_document"
    assert error.value.path == "csp_store.json"


def test_store_identity_policy(store_document: dict) -> None:
    """Compare scheme identities without accepting another store or changing bytes."""

    def identity(store: StoreUri) -> StoreUri:
        return StoreUri(str(store).lower()) if store.scheme == "csp+demo" else store

    raw = dump(store_document)
    alias = StoreUri("csp+demo://Example/Store")
    with pytest.raises(InvalidDataError, match="canonical store identity"):
        validate_store(raw, alias)
    validate_store(raw, alias, store_identity=identity)
    assert dump(store_document) == raw
    with pytest.raises(InvalidDataError, match="canonical store identity"):
        validate_store(raw, StoreUri("csp+demo://other/store"), store_identity=identity)


def test_metadata_scheme_is_canonical(store_document: dict) -> None:
    """Persisted metadata uses a lowercase scheme even though caller schemes compare insensitively."""
    store_document["uri"] = "CSP+HTTPS://github.com/alice/store"
    with pytest.raises(InvalidDataError):
        validate_store(dump(store_document), StoreUri("csp+https://github.com/alice/store"))
