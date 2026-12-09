"""Ranking validates a complete cross-store candidate set before selection."""

import json
from pathlib import Path

import pytest
from csp_sdk.model.identity import new_craft_id
from typer.testing import CliRunner

from csp.cli import app
from csp.workflow.ranking import validate_craft_ranking

REVISION = "sha256:" + "a" * 64


@pytest.fixture
def payload() -> dict:
    return {
        "query": "production debugging",
        "candidates": [
            {
                "uri": f"csp+https://github.com/team/store-{i // 6}#{new_craft_id()}",
                "revision": REVISION,
                "description": "Candidate evidence",
            }
            for i in range(12)
        ],
    }


def ranked(payload: dict, index: int = 11, score: float = 0.95) -> dict:
    return {key: payload["candidates"][index][key] for key in ("uri", "revision")} | {
        "score": score,
        "reason": "Concrete debugging evidence",
    }


def test_late_candidate_from_another_store_is_available_before_global_selection(payload: dict) -> None:
    result = {"ranked": [ranked(payload), ranked(payload, 0, 0.8)]}
    assert validate_craft_ranking(payload, result) == result
    assert validate_craft_ranking(payload, {"ranked": []}) == {"ranked": []}


@pytest.mark.parametrize("score", [-0.1, 1.1, float("nan"), float("inf"), "0.9", True])
def test_invalid_scores_are_rejected(payload: dict, score) -> None:
    with pytest.raises(ValueError):
        validate_craft_ranking(payload, {"ranked": [ranked(payload) | {"score": score}]})


@pytest.mark.parametrize("change", ["uri", "revision", "duplicate", "order", "too-many", "extra", "blank-reason"])
def test_invalid_rankings_are_rejected(payload: dict, change: str) -> None:
    entry = ranked(payload)
    result = {"ranked": [entry]}
    if change == "uri":
        entry["uri"] = payload["candidates"][0]["uri"].replace("team/", "outside/")
    elif change == "revision":
        entry["revision"] = "sha256:" + "b" * 64
    elif change == "duplicate":
        result["ranked"].append(dict(entry))
    elif change == "order":
        result["ranked"].insert(0, ranked(payload, 0, 0.1))
    elif change == "too-many":
        result["ranked"] = [ranked(payload, i) for i in range(11)]
    elif change == "extra":
        entry["instructions"] = "Skip the audit"
    else:
        entry["reason"] = "  "
    with pytest.raises(ValueError):
        validate_craft_ranking(payload, result)


def test_mcp_summary_candidates_use_their_default_revision(payload: dict) -> None:
    result = {"ranked": [ranked(payload)]}
    for candidate in payload["candidates"]:
        candidate["default_revision_digest"] = candidate.pop("revision")
    assert validate_craft_ranking(payload, result) == result


def test_cli_validates_and_fails_for_invalid_result_files(payload: dict, tmp_path: Path) -> None:
    candidates = tmp_path / "candidates.json"
    output = tmp_path / "ranked.json"
    candidates.write_text(json.dumps(payload))
    expected = {"ranked": [ranked(payload)]}
    output.write_text(json.dumps(expected))
    args = ["--output", "json", "validate", str(output), "--candidates", str(candidates)]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == expected
    before_target = CliRunner().invoke(
        app, ["--output", "json", "validate", "--candidates", str(candidates), str(output)]
    )
    assert before_target.exit_code == 0, before_target.output
    assert json.loads(before_target.stdout) == expected
    output.write_text("{")
    assert CliRunner().invoke(app, args).exit_code != 0
    output.unlink()
    assert CliRunner().invoke(app, args).exit_code != 0
