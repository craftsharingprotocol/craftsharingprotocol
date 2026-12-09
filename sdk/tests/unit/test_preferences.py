"""Portable preference rendering uses supplied values without acquiring missing ones."""

import pytest

from csp_sdk.model import Preference
from csp_sdk.model.preferences import render_preferences


def declaration(key: str) -> Preference:
    """Declare a local value without giving the renderer an acquisition capability."""
    return Preference(key=key, acquire=f"Ask the user for {key}")


@pytest.mark.parametrize(("value", "rendered"), [("east", "east"), (0, "0"), (False, "False")])
def test_supplied_values_replace_only_declared_preference_tokens(value: object, rendered: str) -> None:
    """Falsy values resolve, and unrelated template text is preserved exactly."""
    result = render_preferences("{{csp_pref.region}} {{other.token}}", [declaration("region")], {"region": value})
    assert result.rendered == f"{rendered} {{{{other.token}}}}"
    assert result.ok
    assert not result.unresolved
    assert not result.undeclared


@pytest.mark.parametrize("value", [None, "", " \t\n"])
def test_missing_or_blank_values_remain_tokens(value: object) -> None:
    """Missing values are reported without embedding or following acquisition instructions."""
    body = "{{ csp_pref.region }} and {{csp_pref.region}}"
    result = render_preferences(body, [declaration("region")], {"region": value})
    assert result.rendered == body
    assert result.unresolved == ("region",)
    assert not result.ok


def test_undeclared_keys_do_not_expose_supplied_values() -> None:
    """A value outside the Craft's declarations cannot be rendered by an undeclared token."""
    result = render_preferences("{{csp_pref.unknown}}", [], {"unknown": "private-value"})
    assert result.rendered == "{{csp_pref.unknown}}"
    assert result.undeclared == ("unknown",)
    assert result.unresolved == ()
    assert not result.ok


def test_client_supplies_missing_value_wording() -> None:
    """Both missing and undeclared values use the client-selected placeholder."""
    calls = []

    def missing(key: str) -> str:
        calls.append(key)
        return f"[missing {key}]"

    result = render_preferences(
        "{{csp_pref.region}} {{csp_pref.unknown}}", [declaration("region")], {}, missing=missing
    )
    assert result.rendered == "[missing region] [missing unknown]"
    assert calls == ["region", "unknown"]
    assert result.unresolved == ("region",)
    assert result.undeclared == ("unknown",)


def test_diagnostics_are_unique_and_ordered_without_mutating_values() -> None:
    """Repeated tokens produce stable diagnostics and leave local values untouched."""
    values = {"a": "resolved"}
    result = render_preferences(
        "{{csp_pref.z}} {{csp_pref.b}} {{csp_pref.z}} {{csp_pref.a}}",
        [declaration("z"), declaration("b"), declaration("a")],
        values,
    )
    assert result.unresolved == ("b", "z")
    assert result.rendered.endswith("resolved")
    assert values == {"a": "resolved"}
