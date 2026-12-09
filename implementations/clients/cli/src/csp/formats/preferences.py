"""Resolved workspace preference values."""

from collections.abc import Iterable
from typing import Any

from csp_sdk.model import Preference
from csp_sdk.model.documents import load
from csp_sdk.model.errors import InvalidDataError
from csp_sdk.model.preferences import is_resolved_value
from pydantic import TypeAdapter, ValidationError

from csp.formats.craft_state import PREFERENCES_FILE

_KEY = TypeAdapter(Preference.model_fields["key"].rebuild_annotation())


def parse_preferences(raw: bytes, *, keys: Iterable[str] | None = None) -> dict[str, Any]:
    """Read resolved workspace values, optionally checking the owning Craft's keys."""
    try:
        values = load(raw, PREFERENCES_FILE, yaml_document=True)
    except InvalidDataError as exc:
        raise InvalidDataError(PREFERENCES_FILE, "expected a valid YAML mapping", code=exc.code) from exc
    declared = set(keys) if keys is not None else None
    for key, value in values.items():
        try:
            _KEY.validate_python(key)
        except ValidationError:
            raise InvalidDataError(key, "invalid preference key", code="invalid_preference") from None
        if declared is not None and key not in declared:
            raise InvalidDataError(key, "key has no declared preference", code="undeclared_preference")
        if not is_resolved_value(value):
            raise InvalidDataError(key, "value must be resolved", code="unresolved_preference")
    return values
