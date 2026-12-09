"""Tests for CSP Pydantic models."""

from __future__ import annotations

import pytest

from csp.formats.craft_loaded import CraftLoadedEvent
from tests.analytics_helpers import usage_record

# ---------------------------------------------------------------------------
# Skill models
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SkillMetadataDef and SkillDef
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# CraftMetadataDef
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# CraftLoadedEvent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", [1, 2, 3, 5])
def test_usage_record_rejects_other_schema_versions(version: int) -> None:
    document = usage_record().model_dump(by_alias=True, exclude_none=True)
    document["schema_version"] = version
    with pytest.raises(ValueError):
        CraftLoadedEvent.parse(document)
