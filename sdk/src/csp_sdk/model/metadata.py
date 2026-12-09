"""Craft metadata and revision history independent of storage and transport."""

from dataclasses import dataclass

from pydantic import ValidationError

from csp_sdk.model._metadata import MAX_METADATA_BYTES, Metadata
from csp_sdk.model.craft_document import CRAFT_DOCUMENT_FILENAME, split_craft_document
from csp_sdk.model.documents import dump, load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.identity import UserUri
from csp_sdk.model.preferences import check_preference_tokens
from csp_sdk.model.spec_version import require_spec_version


@dataclass(frozen=True)
class CraftMetadata:
    """Immutable frontmatter projection with a detached document view."""

    id: str
    name: str
    description: str
    kinds: tuple[str, ...]
    authors: tuple[UserUri, ...]
    applicability_contexts: tuple[str, ...] | None
    exclusion_contexts: tuple[str, ...] | None
    tags: tuple[str, ...] | None
    unknown_fields: tuple[str, ...]
    raw: bytes

    @property
    def revision_author(self) -> UserUri:
        """Return the actor credited by the final event in this revision's provenance."""
        return UserUri(self.document()["provenance"][-1]["by"])

    def document(self) -> dict:
        """Return a detached document for explicit serialization or revision editing."""
        return load(self.raw, CRAFT_DOCUMENT_FILENAME)

    def known_document(self) -> dict:
        """Return a detached document without top-level keys this SDK does not define.

        Use it wherever metadata reaches an agent. Unknown keys have no defined meaning
        or audience, so they must not be presented as Craft metadata.
        """
        return {key: value for key, value in self.document().items() if key not in self.unknown_fields}


def parse_metadata(raw: bytes, *, yaml_document: bool = True) -> CraftMetadata:
    """Validate Craft frontmatter or its JSON projection and retain a detached JSON view."""
    data = load(raw, CRAFT_DOCUMENT_FILENAME, yaml_document=yaml_document, limit=MAX_METADATA_BYTES)
    require_spec_version(data, CRAFT_DOCUMENT_FILENAME)
    try:
        schema = Metadata.model_validate(data)
    except ValidationError as exc:
        raise InvalidDataError(CRAFT_DOCUMENT_FILENAME, str(exc)) from exc
    return CraftMetadata(
        schema.id,
        schema.name,
        schema.description,
        tuple(schema.kinds),
        tuple(dict.fromkeys(p.by for p in schema.provenance)),
        tuple(schema.applicability_contexts) if schema.applicability_contexts is not None else None,
        tuple(schema.exclusion_contexts) if schema.exclusion_contexts is not None else None,
        tuple(schema.tags) if schema.tags is not None else None,
        tuple(schema.model_extra or ()),
        dump(data),
    )


def parse_craft_document(raw: bytes) -> CraftMetadata:
    """Validate a draft's frontmatter and body tokens without requiring a manifest."""
    header, body, _ = split_craft_document(raw)
    metadata = parse_metadata(header)
    check_preference_tokens(body, (entry["key"] for entry in metadata.document().get("preferences", [])))
    return metadata


def check_history(parent: "CraftMetadata", child: "CraftMetadata", parent_digest: str) -> None:
    """Require revisions to preserve identity and history while appending provenance."""
    before, after = parent.document(), child.document()
    events = before["provenance"]
    if (
        parent.id != child.id
        or after["provenance"][: len(events)] != events
        or len(after["provenance"]) <= len(events)
        or after["provenance"][len(events)]["parent"] != parent_digest
    ):
        raise InvalidDataError(
            "provenance", "changed revisions must preserve the parent ID and history and append a revision"
        )
    check_kinds(parent, child)


def check_kinds(parent: "CraftMetadata", child: "CraftMetadata") -> None:
    """Require a craft to stay an intention, or stay a non-intention, under one ID."""
    if ("intention" in parent.kinds) != ("intention" in child.kinds):
        raise InvalidDataError("kinds", "an intention and its answer require different IDs")
