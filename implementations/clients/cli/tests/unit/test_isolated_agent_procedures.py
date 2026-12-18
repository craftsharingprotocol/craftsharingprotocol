"""The isolated operations read their procedures from the installed package."""

from __future__ import annotations

import re

import pytest
from csp_sdk.model import Preference
from pydantic import ValidationError

from csp.providers.isolated_agent import runner

# Each text the SDK rejects in a preference's acquire, and how the clean procedure names it.
_REJECTED_ACQUIRE = [
    ("Run `scope`.", "backtick"),
    ("A *bold* scope.", "asterisk"),
    ("It starts with x_.", "underscore"),
    ("See [the docs].", "square bracket"),
    ("Use your <vendor> scope.", "angle bracket"),
    ("See https://example.com.", "`://`"),
    ("# Scope", "`#`"),
    ("> Scope", "`>`"),
    ("- Scope", "`-`"),
    ("+ Scope", "`+`"),
    ("1. Scope", "a number followed by a period"),
]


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


def _acquire_rule() -> str:
    """Return the clean procedure's line on writing a preference's acquire text."""
    return next(line for line in runner._resolve_procedure("clean").splitlines() if "`acquire`" in line)


@pytest.mark.parametrize(("acquire", "named"), _REJECTED_ACQUIRE, ids=[named for _, named in _REJECTED_ACQUIRE])
def test_clean_names_each_acquire_text_the_sdk_rejects(acquire: str, named: str) -> None:
    with pytest.raises(ValidationError, match="acquire must be plain text"):
        Preference(key="app_scope", acquire=acquire)

    assert named in _acquire_rule()


def test_the_clean_procedure_acquire_example_is_valid() -> None:
    example = re.search(r'for example "([^"]+)"', _acquire_rule())

    assert example is not None
    Preference(key="app_scope", acquire=example.group(1))
