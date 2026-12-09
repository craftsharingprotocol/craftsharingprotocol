"""Usage reports are built from retained local events."""

import json

import pytest
from csp_sdk.model.identity import new_craft_id
from typer.testing import CliRunner

from csp.cli import app
from csp.workspace import Workspace
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider
from tests.analytics_helpers import CRAFT_ID, OTHER_ID, usage_record

runner = CliRunner()


def _run(workspace, *args, output="json"):
    return runner.invoke(app, ["--workspace", str(workspace.root), "--output", output, "usage", *args])


def _append(workspace, rows):
    events = AnalyticsEventsFileSystemProvider(workspace.analytics_dir, "csp.craft.loaded")
    for craft_id, conversation, day in rows:
        events.append(
            usage_record(craft_id=craft_id, conversation_id=conversation, timestamp=f"2026-01-0{day}T12:00:00Z")
        )
    return events


ROWS = (
    (CRAFT_ID, "s1", 1),
    (CRAFT_ID, "s1", 2),
    (OTHER_ID, "s1", 3),
    (OTHER_ID, "s2", 4),
    (OTHER_ID, None, 5),
)


def test_report_has_totals_and_ranked_crafts_and_deduplicates_conversations(tmp_path):
    workspace = Workspace(root=tmp_path)
    events = _append(workspace, ROWS)
    original = events.path.read_bytes()

    result = _run(workspace)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["local"] == {
        "loads": 5,
        "crafts": 2,
        "conversations": 2,
        "last_loaded_at": "2026-01-05T12:00:00.000Z",
    }
    crafts = report["crafts"]
    assert [craft["craft_id"] for craft in crafts] == [OTHER_ID, CRAFT_ID]
    assert sum(craft["loads"] for craft in crafts) == report["local"]["loads"]
    assert sum(craft["conversations"] for craft in crafts) == 3
    assert events.path.read_bytes() == original


def test_limit_trims_the_ranking_but_not_the_totals(tmp_path):
    workspace = Workspace(root=tmp_path)
    _append(workspace, ROWS)

    report = json.loads(_run(workspace, "--limit", "1").output)
    assert [craft["craft_id"] for craft in report["crafts"]] == [OTHER_ID]
    assert report["local"]["crafts"] == 2
    assert report["local"]["loads"] == 5

    plain = _run(workspace, "--limit", "1", output="plain")
    assert plain.exit_code == 0, plain.output
    assert "Showing 1 of 2 crafts" in plain.output


def test_default_limit_is_ten(tmp_path):
    workspace = Workspace(root=tmp_path)
    events = AnalyticsEventsFileSystemProvider(workspace.analytics_dir, "csp.craft.loaded")
    for i in range(12):
        events.append(usage_record(craft_id=new_craft_id(), timestamp=f"2026-01-01T12:{i:02d}:00Z"))

    report = json.loads(_run(workspace).output)
    assert len(report["crafts"]) == 10
    assert report["local"]["crafts"] == 12


@pytest.mark.parametrize("value", ["0", "-1", "x"])
def test_limit_must_be_a_positive_integer(tmp_path, value):
    assert _run(Workspace(root=tmp_path), "--limit", value).exit_code != 0


@pytest.mark.parametrize("output", ["plain", "rich"])
def test_text_report_shows_totals_and_the_ranking(tmp_path, output):
    workspace = Workspace(root=tmp_path)
    _append(workspace, ROWS)

    result = _run(workspace, output=output)
    assert result.exit_code == 0, result.output
    for text in ("Loads", "Crafts loaded", "Conversations", "Most used", "Convs", "Last loaded"):
        assert text in result.output
    assert "Showing" not in result.output
    assert "adoption" not in result.output.lower()


@pytest.mark.parametrize("output", ["plain", "rich", "json"])
def test_empty_report_shows_zero_local_usage(tmp_path, output):
    result = _run(Workspace(root=tmp_path), output=output)
    assert result.exit_code == 0, result.output
    if output == "json":
        assert json.loads(result.output) == {
            "local": {"loads": 0, "crafts": 0, "conversations": 0},
            "crafts": [],
        }
    else:
        assert "Loads" in result.output
        assert "never" in result.output
        assert "No craft usage recorded yet." in result.output
        assert "adoption" not in result.output.lower()


def test_removed_subcommands_are_rejected(tmp_path):
    for name in ("summary", "crafts"):
        assert _run(Workspace(root=tmp_path), name).exit_code != 0
