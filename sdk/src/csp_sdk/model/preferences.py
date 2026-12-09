"""Craft body preference token checks."""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from csp_sdk.model._metadata import Preference
from csp_sdk.model.errors import InvalidDataError

PREFERENCE_TOKEN_RE = re.compile(r"\{\{\s*csp_pref\.([^{}]*?)\s*\}\}")


@dataclass(frozen=True)
class PreferenceRenderResult:
    """Rendered body and distinct unresolved or undeclared token keys."""

    rendered: str
    unresolved: tuple[str, ...]
    undeclared: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """Whether every preference token resolved to a declared local value."""
        return not self.unresolved and not self.undeclared


def is_resolved_value(value: object) -> bool:
    """Accept supplied values, including zero and false, but not null or blank strings."""
    return value is not None and not (isinstance(value, str) and not value.strip())


def render_preferences(
    body: str,
    preferences: Iterable[Preference],
    values: Mapping[str, object],
    *,
    missing: Callable[[str], str] | None = None,
) -> PreferenceRenderResult:
    """Substitute declared preference tokens using only caller-supplied local values.

    Unresolved and undeclared tokens stay unchanged unless the caller supplies
    a missing-key formatter. No other template namespace is interpreted.
    """
    declared = {preference.key for preference in preferences}
    unresolved: set[str] = set()
    undeclared: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in declared:
            undeclared.add(key)
        elif is_resolved_value(values.get(key)):
            return str(values[key])
        else:
            unresolved.add(key)
        return match.group(0) if missing is None else missing(key)

    rendered = PREFERENCE_TOKEN_RE.sub(replace, body)
    return PreferenceRenderResult(rendered, tuple(sorted(unresolved)), tuple(sorted(undeclared)))


def check_preference_tokens(body: str, keys: Iterable[str]) -> None:
    """Require each csp_pref token to name a declared preference."""
    declared = set(keys)
    for key in PREFERENCE_TOKEN_RE.findall(body):
        if key not in declared:
            raise InvalidDataError("preferences", "undeclared preference token", code="undeclared_preference")
