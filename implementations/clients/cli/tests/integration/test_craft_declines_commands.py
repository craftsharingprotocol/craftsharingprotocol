"""Local decline ws across command, API, persistence, and publication boundaries."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from csp.workflow.declines import set_declined
from csp.workspace import Workspace
from tests.decline_helpers import DIGEST, ID, URI, decline_path, invoke
from tests.decline_helpers import search as search
from tests.fakes import FixedClock


def command(root: Path, *args: str):
    return invoke(root, "craft", "declines", *args)


def test_independent_decisions_list_and_remove(tmp_path):
    assert command(tmp_path, "add", ID, "--search", "--reason", "Irrelevant").exit_code == 0
    assert command(tmp_path, "add", ID, "--publish", "--reason", "Private").exit_code == 0
    result = command(tmp_path, "list")
    assert result.exit_code == 0, result.output
    records = json.loads(result.stdout)["declines"]
    assert [(r["action"], r["target"], r["reason"]) for r in records] == [
        ("publish", ID, "Private"),
        ("search", ID, "Irrelevant"),
    ]
    assert all(r["at"].endswith("Z") for r in records)
    assert command(tmp_path, "remove", ID, "--search").exit_code == 0
    assert json.loads(command(tmp_path, "list", "--search").stdout) == {"declines": []}
    assert len(json.loads(command(tmp_path, "list", "--publish").stdout)["declines"]) == 1
    assert command(tmp_path, "remove", ID, "--publish").exit_code == 0
    assert json.loads(command(tmp_path, "list").stdout) == {"declines": []}


@pytest.mark.parametrize("action", ["search", "publish"])
@pytest.mark.parametrize("target", [ID, DIGEST])
def test_repeated_additions_preserve_timestamp_and_reason(tmp_path, monkeypatch, action, target):
    first = datetime(2026, 11, 4, 17, 30, tzinfo=timezone.utc)
    ws = Workspace(root=tmp_path, clock=FixedClock(first))
    set_declined(ws, target, declined=True, action=action, reason="Remember this")
    later = Workspace(root=tmp_path, clock=FixedClock(first + timedelta(days=1)))
    with monkeypatch.context() as patch:

        def forbidden(*args, **kwargs):
            pytest.fail("Unchanged decline was rewritten")

        patch.setattr("csp.workspace.providers.declines_fs.write_text_atomic", forbidden)
        set_declined(later, target, declined=True, action=action)
        set_declined(later, target, declined=True, action=action, reason="Remember this")
    set_declined(later, target, declined=True, action=action, reason="Another explanation")
    (record,) = later.vault.declines_fs_provider().list()
    assert record.at == "2026-11-04T17:30:00.000Z"
    assert record.reason == "Another explanation"
    assert set_declined(later, target, declined=False, action=action)
    assert set_declined(later, target, declined=False, action=action)


@pytest.mark.parametrize("action", ["--search", "--publish"])
def test_invalid_reason_does_not_write(tmp_path, action):
    assert command(tmp_path, "add", ID, action, "--reason", "Keep").exit_code == 0
    path = decline_path(tmp_path, action=action.removeprefix("--"))
    before = path.read_bytes()
    result = command(tmp_path, "add", ID, action, "--reason", " \t")
    assert result.exit_code == 1, result.output
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "args",
    [
        ("add", ID),
        ("remove", ID),
        ("add", ID, "--search", "--publish"),
        ("remove", ID, "--search", "--publish"),
        ("list", "--search", "--publish"),
        ("add", ID, DIGEST, "--search"),
        ("remove", ID, "--search", "--reason", "Unused"),
    ],
)
def test_invalid_arguments_fail_without_creating_state(tmp_path, args):
    result = command(tmp_path, *args)
    assert result.exit_code == 2, result.output
    assert not (tmp_path / "vault").exists()


def test_empty_list_and_absent_remove_are_read_only(tmp_path):
    assert json.loads(command(tmp_path, "list").stdout) == {"declines": []}
    for action in ("--search", "--publish"):
        assert command(tmp_path, "remove", ID, action).exit_code == 0
    assert not (tmp_path / "vault").exists()


@pytest.mark.parametrize("action", ["--search", "--publish"])
def test_both_scopes_are_independent_and_removal_is_exact(tmp_path, action):
    assert command(tmp_path, "add", DIGEST, action).exit_code == 0
    assert command(tmp_path, "add", ID, action).exit_code == 0
    removed = command(tmp_path, "remove", DIGEST, action)
    assert "Other matching declines" in removed.stdout
    records = json.loads(command(tmp_path, "list", action).stdout)["declines"]
    assert [record["target"] for record in records] == [ID]


def test_publishing_decline_leaves_search_results_visible(tmp_path, search):
    assert command(tmp_path, "add", ID, "--publish").exit_code == 0
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 0
    assert command(tmp_path, "add", DIGEST, "--search").exit_code == 0
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 1
    assert command(tmp_path, "remove", ID, "--publish").exit_code == 0
    assert invoke(tmp_path, "craft", "search", "retry").exit_code == 1


@pytest.mark.parametrize("target", [URI, f"{URI}@{DIGEST}", "invalid", "sha256:abc", DIGEST.upper(), DIGEST + "\n"])
@pytest.mark.parametrize("action", ["--search", "--publish"])
def test_invalid_targets_do_not_create_state(tmp_path, target, action):
    result = command(tmp_path, "add", target, action)
    assert result.exit_code == 1, result.output
    assert not (tmp_path / "vault").exists()


def test_listing_and_publishing_fail_closed_on_corrupt_state(tmp_path):
    from csp.workflow.declines import require_publishable

    path = decline_path(tmp_path, action="publish")
    path.parent.mkdir(parents=True)
    path.write_text("at: []")
    assert command(tmp_path, "list").exit_code == 1
    with pytest.raises(ValueError):
        require_publishable(Workspace(root=tmp_path), ID, DIGEST)
    assert path.read_text() == "at: []"


def test_removing_a_revision_decline_keeps_whole_craft_declined(tmp_path):
    from csp.workflow.declines import require_publishable

    ws = Workspace(root=tmp_path)
    set_declined(ws, ID, declined=True, action="publish")
    set_declined(ws, DIGEST, declined=True, action="publish")
    assert "Other matching declines" in set_declined(ws, DIGEST, declined=False, action="publish")
    with pytest.raises(ValueError, match="Publishing declined"):
        require_publishable(Workspace(root=tmp_path), ID, DIGEST)
