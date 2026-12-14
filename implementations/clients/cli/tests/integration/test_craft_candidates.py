"""Candidate crafts are authored in a temporary folder and removed once their craft is created."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from tests.integration.test_crafts_create import FIELDS, _authored, _crafts, _create, _lose_acknowledgements

runner = CliRunner()


@pytest.fixture
def ws(draft_workspace: Path) -> Path:
    return draft_workspace


def _run(ws: Path, *args: str):  # noqa: ANN202
    return runner.invoke(app, ["--workspace", str(ws), "--user-uri", "github.com/alice", "--output", "json", *args])


def _start(ws: Path) -> dict:
    result = _run(ws, "craft", "candidates", "start")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _candidate(run: dict, name: str, **fields: object) -> Path:
    folder = Path(run["path"]) / name
    return _authored(folder, {**FIELDS, "name": name, **fields})


def test_start_allocates_a_private_run_under_the_scratch_directory(ws: Path) -> None:
    run = _start(ws)

    path = Path(run["path"])
    assert path == (ws / ".scratch" / "candidates" / run["run"]).resolve()
    assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_each_start_allocates_its_own_run(ws: Path) -> None:
    assert _start(ws)["path"] != _start(ws)["path"]


def test_creating_a_candidate_removes_it_but_keeps_the_empty_run(ws: Path) -> None:
    run = _start(ws)
    folder = _candidate(run, "api-clients__retry-with-backoff")

    result = _create(ws, folder)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["craft_uri"]
    assert not folder.exists()
    assert Path(run["path"]).is_dir()
    assert len(list(_crafts(ws).iterdir())) == 1


def test_creating_one_candidate_keeps_the_others_in_the_run(ws: Path) -> None:
    run = _start(ws)
    first = _candidate(run, "api-clients__retry-with-backoff")
    second = _candidate(run, "api-clients__bounded-concurrency")

    assert _create(ws, first).exit_code == 0

    assert not first.exists()
    assert second.is_dir() and Path(run["path"]).is_dir()
    assert _create(ws, second).exit_code == 0
    assert not second.exists() and Path(run["path"]).is_dir()


def test_an_uncertain_creation_keeps_the_candidate_for_a_retry(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _start(ws)
    folder = _candidate(run, "api-clients__retry-with-backoff")
    _lose_acknowledgements(monkeypatch)

    assert _create(ws, folder).exit_code == 1

    assert folder.is_dir() and Path(run["path"]).is_dir()


def test_a_rejected_candidate_is_kept(ws: Path) -> None:
    run = _start(ws)
    folder = _candidate(run, "api-clients__retry-with-backoff", description="x" * 2000)

    result = _create(ws, folder)

    assert result.exit_code == 1
    assert folder.is_dir()


def test_a_folder_outside_the_scratch_directory_is_left_unchanged(ws: Path, tmp_path: Path) -> None:
    folder = _authored(tmp_path / "authored")

    assert _create(ws, folder).exit_code == 0

    assert (folder / "CRAFT.md").is_file()


def test_finish_removes_the_run_and_what_is_left_in_it(ws: Path) -> None:
    run = _start(ws)
    _candidate(run, "api-clients__retry-with-backoff")

    result = _run(ws, "craft", "candidates", "finish", run["run"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"run": run["run"], "finished": True}
    assert not Path(run["path"]).exists()


def test_the_documented_sequence_ends_cleanly_after_the_last_candidate_is_created(ws: Path) -> None:
    run = _start(ws)
    folder = _candidate(run, "api-clients__retry-with-backoff")

    assert _create(ws, folder).exit_code == 0
    result = _run(ws, "craft", "candidates", "finish", run["run"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"run": run["run"], "finished": True}


def test_candidates_created_in_a_later_batch_are_removed_and_finish_succeeds(ws: Path) -> None:
    run = _start(ws)
    first = _candidate(run, "api-clients__retry-with-backoff")
    assert _create(ws, first).exit_code == 0
    assert not first.exists() and Path(run["path"]).is_dir()

    second = _candidate(run, "api-clients__bounded-concurrency")
    assert _create(ws, second).exit_code == 0
    assert not second.exists()

    result = _run(ws, "craft", "candidates", "finish", run["run"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"run": run["run"], "finished": True}
    assert not Path(run["path"]).exists()


def test_a_failure_to_remove_the_candidate_does_not_fail_a_created_craft(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _start(ws)
    folder = _candidate(run, "api-clients__retry-with-backoff")

    def refuse(self, path):  # noqa: ANN001, ANN202
        raise PermissionError("denied")

    monkeypatch.setattr("csp.workspace.providers.scratch_fs.ScratchFileSystemProvider.discard_entry", refuse)

    result = _create(ws, folder)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["craft_uri"]
    assert "could not be removed" in result.stderr
    assert len(list(_crafts(ws).iterdir())) == 1


@pytest.mark.parametrize("run", ["../escape", "not-a-run"])
def test_finish_rejects_a_run_that_does_not_exist(ws: Path, run: str) -> None:
    result = _run(ws, "craft", "candidates", "finish", run)

    assert result.exit_code == 1
    assert "error" in json.loads(result.stdout)
