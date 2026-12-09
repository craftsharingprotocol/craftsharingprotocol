"""The isolated operations read their procedures from the installed package."""

from __future__ import annotations

import pytest

from csp.providers.isolated_agent import runner


@pytest.mark.parametrize("name", sorted(runner._OPERATIONS))
def test_each_operation_has_a_packaged_procedure(name: str) -> None:
    assert runner._resolve_procedure(name).strip()


@pytest.mark.parametrize("name", ["", "../audit", "AUDIT", "unknown", None, 7])
def test_an_operation_outside_the_allowed_set_is_rejected(name: object) -> None:
    with pytest.raises(runner.AgentBodyError):
        runner._resolve_procedure(name)


def test_a_job_naming_an_unknown_operation_fails_before_any_host_starts() -> None:
    result = runner.run_one({"agent": "shell", "add_dirs": ["/x"]}, 1, lambda: pytest.fail("no workspace is needed"))

    assert result["exit"] == 1
    assert result["error"].startswith("agent body: ")
    assert result["add_dirs"] == ["/x"]


def test_clean_includes_the_shared_audience_rules_in_place() -> None:
    procedure = runner._resolve_procedure("clean")
    rules = runner._read_procedure("audience_rules.md")

    assert procedure.count(rules) == 1
    assert procedure.index("## Destinations") < procedure.index(rules) < procedure.index("## Editing boundaries")
    assert "<!-- include:" not in procedure


def test_a_missing_fragment_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    read = runner._read_procedure

    def without_rules(filename: str) -> str:
        if filename == "audience_rules.md":
            raise runner.AgentBodyError("missing procedure: audience_rules.md")
        return read(filename)

    monkeypatch.setattr(runner, "_read_procedure", without_rules)
    with pytest.raises(runner.AgentBodyError, match="audience_rules.md"):
        runner._resolve_procedure("clean")


def test_audit_checks_destinations_against_the_same_audience_rules_as_clean() -> None:
    procedure = runner._resolve_procedure("audit")
    rules = runner._read_procedure("audience_rules.md")

    assert procedure.count(rules) == 1
    assert procedure.index("## Step 3") < procedure.index(rules) < procedure.index("## Step 4")
    assert rules in runner._resolve_procedure("clean")
