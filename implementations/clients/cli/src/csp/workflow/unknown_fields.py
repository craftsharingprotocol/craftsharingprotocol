"""Warnings for unknown top-level CRAFT.md fields, which carry no defined meaning or audience."""

from csp_sdk.model.metadata import CraftMetadata


def unknown_fields_warning(metadata: CraftMetadata, outcome: str) -> list[str]:
    """Count unknown fields without repeating their untrusted names or values."""
    count = len(metadata.unknown_fields)
    if not count:
        return []
    noun = "field" if count == 1 else "fields"
    return [f"{count} unknown metadata {noun} {outcome}"]
