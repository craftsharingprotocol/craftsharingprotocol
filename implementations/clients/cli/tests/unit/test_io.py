"""Round-trip tests for csp.io's YAML parse and dump functions.

Covers the exact shapes issue #73 worried a hand-rolled parser could
misinterpret: PyYAML block-style lists, multi-line strings, quoted strings
with special characters, and nested list-of-dict.
"""

from __future__ import annotations

from typing import Optional

import pytest
from pydantic import BaseModel

from csp.io import dump_yaml_model, parse_yaml


class _Item(BaseModel):
    name: str
    note: Optional[str] = None


class _Fixture(BaseModel):
    title: str
    tags: list[str]
    description: str
    items: list[_Item]


def _sample() -> _Fixture:
    return _Fixture(
        title="a title: with a colon, \"quotes\", and a 'single' quote",
        tags=["alpha", "beta-two", "gamma_three"],
        description="line one\nline two\nline three\n",
        items=[
            _Item(name="first", note="has a note"),
            _Item(name="second", note=None),
        ],
    )


def test_dump_yaml_model_uses_block_style_lists() -> None:
    text = dump_yaml_model(_sample())
    assert "[" not in text
    assert "- alpha" in text
    assert "- beta-two" in text


def test_parse_yaml_round_trips_dump_yaml_model() -> None:
    fixture = _sample()
    text = dump_yaml_model(fixture)
    data = parse_yaml(text)
    assert data["title"] == fixture.title
    assert data["tags"] == fixture.tags
    assert data["description"] == fixture.description
    assert data["items"] == [
        {"name": "first", "note": "has a note"},
        {"name": "second"},
    ]


def test_parse_yaml_preserves_multiline_strings() -> None:
    text = dump_yaml_model(_sample())
    data = parse_yaml(text)
    assert data["description"] == "line one\nline two\nline three\n"


def test_parse_yaml_preserves_quoted_special_characters() -> None:
    text = dump_yaml_model(_sample())
    data = parse_yaml(text)
    assert data["title"] == "a title: with a colon, \"quotes\", and a 'single' quote"


def test_parse_yaml_preserves_nested_list_of_dict() -> None:
    text = dump_yaml_model(_sample())
    data = parse_yaml(text)
    assert isinstance(data["items"], list)
    assert all(isinstance(item, dict) for item in data["items"])
    assert data["items"][0]["name"] == "first"
    assert data["items"][1]["name"] == "second"


def test_parse_yaml_rejects_non_mapping() -> None:
    with pytest.raises(ValueError, match="mapping"):
        parse_yaml("- just\n- a\n- list\n")
