"""Portable Craft catalog summaries and validation."""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import ValidationError

from csp_sdk.model._catalog import CraftSummarySchema, SearchSummarySchema
from csp_sdk.model.documents import MAX_DOCUMENT_BYTES, dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import CraftUri, StoreUri

CRAFT_CATALOG_FILENAME = "crafts_catalog.json"
CATALOG_SPEC = "0.19.0"
ADDRESS_MEMBERS = ("id", "uri")


@dataclass(frozen=True)
class SearchEntry:
    """A search summary that does not establish complete revision validity."""

    uri: CraftUri
    default_revision_digest: str
    name: str
    description: str
    raw: bytes


def summary_entry(store: StoreUri, craft_id: str, summary: Mapping[str, object]) -> SearchEntry:
    """Validate a catalog summary and address it in `store`, without claiming complete revision integrity."""
    try:
        schema = CraftSummarySchema.model_validate(summary)
        if "intention" in schema.kinds and schema.kinds != ["intention"]:
            raise ValueError("invalid summary kinds")
        uri = CraftUri(store, craft_id)
    except (ValidationError, ValueError) as exc:
        raise InvalidDataError("catalog entry", str(exc)) from exc
    raw = dump({"id": craft_id, "uri": str(uri), **summary})
    return SearchEntry(uri, schema.default_revision_digest, schema.default_revision_name, schema.description, raw)


def parse_summary(raw: bytes) -> SearchEntry:
    """Validate an addressed summary: a catalog summary with its `id` and unpinned `uri`."""
    data = load(raw, "catalog entry")
    try:
        uri = CraftUri.parse(data.pop("uri"))
        if uri.digest is not None or uri.id != data.pop("id"):
            raise ValueError("invalid summary identity")
    except (KeyError, AttributeError, ValueError) as exc:
        raise InvalidDataError("catalog entry", str(exc)) from exc
    return summary_entry(uri.store, uri.id, data)


def parse_search_summary(raw: bytes) -> SearchEntry:
    """Parse an addressed search summary document."""
    return search_summary_entry(load(raw, "catalog entry"))


def search_summary_entry(data: Mapping[str, object]) -> SearchEntry:
    """Build a validated search summary of an eligible default revision."""
    document = dict(data)
    try:
        schema = SearchSummarySchema.model_validate(document)
        uri = CraftUri.parse(schema.uri)
        if (
            uri.id != schema.id
            or uri.digest is not None
            or ("intention" in schema.kinds and schema.kinds != ["intention"])
        ):
            raise ValueError("invalid summary identity or kinds")
        raw = dump(document)
    except (ValidationError, ValueError) as exc:
        raise InvalidDataError("catalog entry", str(exc)) from exc
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise InvalidDataError("catalog entry", "document exceeds limit", code="invalid_document")
    return SearchEntry(uri, schema.default_revision_digest, schema.default_revision_name, schema.description, raw)


def search_summary(entry: SearchEntry) -> SearchEntry:
    """Project a catalog summary for search after lifecycle filtering."""
    data = load(entry.raw, "catalog entry")
    data.pop("default_revision_revoked", None)
    data["deprecated"] = bool(data.get("deprecated"))
    return search_summary_entry(data)


def stored_summary(entry: SearchEntry) -> dict:
    """Return the entry's summary as `crafts_catalog.json` persists it, without its address."""
    return {key: value for key, value in load(entry.raw, "catalog entry").items() if key not in ADDRESS_MEMBERS}


def catalog_document(store: StoreUri | str, summaries: Mapping[str, Mapping[str, object]]) -> bytes:
    """Encode `crafts_catalog.json` for one store from its summaries keyed by Craft ID."""
    return dump({"csp_spec": CATALOG_SPEC, "store_uri": str(store), "crafts": dict(summaries)})


def parse_catalog(raw: bytes, store: StoreUri) -> tuple[SearchEntry, ...]:
    """Validate a complete `crafts_catalog.json` for `store`; membership is checked against the store separately."""
    data = load(raw, CRAFT_CATALOG_FILENAME, limit=len(raw))
    crafts = data.get("crafts")
    if (
        set(data) != {"csp_spec", "store_uri", "crafts"}
        or data["csp_spec"] != CATALOG_SPEC
        or data["store_uri"] != str(store)
        or not isinstance(crafts, dict)
    ):
        raise InvalidDataError("catalog", "projection does not cover this store")
    if not all(isinstance(summary, dict) for summary in crafts.values()):
        raise InvalidDataError("catalog", "invalid summaries")
    return tuple(summary_entry(store, craft_id, summary) for craft_id, summary in crafts.items())
