"""Implementation reference tables derive from local validation models."""

from pathlib import Path

import pytest

from csp_cli_tools.field_tables import (
    PAGES,
    UnrenderableSchemaError,
    begin_marker,
    end_marker,
    render,
    render_for,
    sync,
)


def test_every_field_table_has_rows() -> None:
    """No covered schema may render a bare header with no field rows.

    A RootModel over a map carries no ``properties`` on its root node, so the
    naive walk emits a header and nothing else. That reads as a passing check and
    documents nothing, so an empty render raises instead.
    """
    for schema in sorted({schema for _, schema in PAGES}):
        table = render_for(schema)
        rows = [line for line in table.splitlines() if line.startswith("| `")]
        assert rows, f"{schema} renders a field table with no rows"


def test_render_rejects_a_schema_with_no_fields() -> None:
    """An unrenderable schema raises rather than yielding an empty table."""
    with pytest.raises(UnrenderableSchemaError):
        render({"title": "Empty", "type": "object"})


def test_sync_reports_and_repairs_stale_tables(tmp_path: Path) -> None:
    regions: dict[str, str] = {}
    for relative, name in PAGES:
        regions[relative] = regions.get(relative, "") + f"{begin_marker(name)}\n{end_marker(name)}\n"
    for relative, markers in regions.items():
        page = tmp_path / relative
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"Before\n{markers}After\n")
    report = sync(tmp_path, write=False)
    assert not report["errors"]
    assert len(report["stale"]) == len(PAGES)
    assert report["fields"] > 0
    assert report["required"] > 0
    sync(tmp_path)
    assert not sync(tmp_path, write=False)["stale"]
    for relative, name in PAGES:
        text = (tmp_path / relative).read_text()
        assert text.startswith("Before\n")
        assert text.endswith("After\n")
        assert render_for(name) in text


def test_sync_fails_when_a_reference_page_or_markers_are_missing(tmp_path: Path) -> None:
    assert len(sync(tmp_path, write=False)["errors"]) == len(PAGES)
    relative, _ = PAGES[0]
    page = tmp_path / relative
    page.parent.mkdir(parents=True)
    page.write_text("No generated region\n")
    report = sync(tmp_path, write=False)
    assert any("missing or misordered" in error for error in report["errors"])
