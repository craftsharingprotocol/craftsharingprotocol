"""Check packaged store recipes against the installed CLI command tree."""

from __future__ import annotations

import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "csp"


def test_active_recipes_do_not_invoke_retired_command_groups() -> None:
    retired = re.compile(r"\bcsp(?:\s+--output\s+[\w*]+)?\s+(?:crafts|stores|profile)\b")
    sources = [*PLUGIN.joinpath("skills").rglob("*.md"), *PLUGIN.joinpath("scripts").glob("*.sh")]
    for path in sources:
        text = path.read_text()
        assert retired.search(text) is None, str(path.relative_to(PLUGIN))


def test_active_recipes_do_not_select_a_home_store() -> None:
    retired = re.compile(r"home[ -]store|csp-home|home:\s*true", re.IGNORECASE)
    for directory in ("skills", "rankers"):
        for path in PLUGIN.joinpath(directory).rglob("*.md"):
            assert retired.search(path.read_text()) is None, str(path.relative_to(PLUGIN))
