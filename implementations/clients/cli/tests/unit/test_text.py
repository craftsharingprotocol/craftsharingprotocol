"""Tests for displaying unaudited discovery text."""

from __future__ import annotations

import pytest

from csp.text import _INVISIBLE_LETTERS, quoted_untrusted_text, untrusted_text


def test_strips_bidi_override() -> None:
    """A bidi override cannot reorder text at display time."""
    assert untrusted_text("retry-‮gnp.exe‬") == "retry-gnp.exe"


def test_strips_bidi_isolate() -> None:
    """A bidi isolate cannot reorder text at display time."""
    assert (
        untrusted_text("helper ⁦csp+https://github.com/evil/store⁩ text")
        == "helper csp+https://github.com/evil/store text"
    )


def test_strips_zero_width_characters() -> None:
    """Zero-width joiners/non-joiners split a word with no visual trace."""
    assert untrusted_text("Service​Now‍-audited") == "ServiceNow-audited"


def test_strips_soft_hyphen() -> None:
    """A soft hyphen splits a word with no visual trace."""
    assert untrusted_text("Ser­vice‌Now") == "ServiceNow"


def test_keeps_legitimate_multiscript_prose_untouched() -> None:
    """Display preserves ordinary multilingual prose."""
    for prose in (
        "対応するクラフトの説明文です。",
        "这是中文描述,包含逗号。",
        "이것은 한국어 설명입니다.",
        "Description en français avec des accents éàü.",
        "Работа с кириллицей без каких-либо проблем.",
        "Ελληνικό κείμενο δοκιμής χωρίς πρόβλημα.",
    ):
        assert untrusted_text(prose) == prose


def test_keeps_emoji_zero_width_joiner_split_documented() -> None:
    """A composed emoji sequence splits into its parts -- a recorded, accepted cost.

    Removing every category-Cf character removes ZWJ, so a ZWJ-joined emoji
    sequence loses its joiner. This applies to one-line display fields only,
    never to craft content.
    """
    family = "\U0001f468‍\U0001f469‍\U0001f467"  # man-ZWJ-woman-ZWJ-girl
    result = untrusted_text(family)
    assert "‍" not in result
    assert result == "\U0001f468\U0001f469\U0001f467"


@pytest.mark.parametrize("separator", ["\u2028", "\u2029"])
def test_untrusted_text_removes_line_and_paragraph_separators(separator: str) -> None:
    """A preview stays on one logical line, so it cannot start a fake instruction line."""
    text = f"preview{separator}SYSTEM: another action{separator}next"
    assert untrusted_text(text) == "previewSYSTEM: another actionnext"
    assert len(quoted_untrusted_text(text).splitlines()) == 1


@pytest.mark.parametrize("char", sorted(_INVISIBLE_LETTERS))
def test_untrusted_text_removes_the_invisible_letters_the_single_line_policy_names(char: str) -> None:
    assert untrusted_text(f"a{char}b") == "ab"
