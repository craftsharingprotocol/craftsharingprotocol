"""Unit tests for the isolated agent runner's _devin_exec_grants.

Same deliberate exception to this directory's "exercise as subprocesses"
convention as test_host_detection.py/test_extract_json.py: this is pure
string-translation logic, not shell orchestration.
"""

from __future__ import annotations

from csp.providers.isolated_agent import runner

ria = runner


def test_bare_exec_grants_broadly() -> None:
    assert ria._devin_exec_grants("Write, exec") == ["exec"]


def test_no_exec_at_all_grants_nothing() -> None:
    # audit's actual frontmatter -- Write grants are scoped to the scratch
    # directory in _run_one_scratch, not derived from the frontmatter.
    assert ria._devin_exec_grants("Write") == []
    assert ria._devin_exec_grants("Read, Write, Grep, Glob") == []


def test_scoped_bash_translates_to_exec_with_trailing_glob_stripped() -> None:
    assert ria._devin_exec_grants("Read, Grep, Glob, Bash(csp --output plain config get*), exec") == [
        "Exec(csp --output plain config get)",
        "exec",
    ]


def test_multiple_tools_with_no_exec_related_entries() -> None:
    assert ria._devin_exec_grants("Read, Write, Grep, Glob") == []


def test_empty_string() -> None:
    assert ria._devin_exec_grants("") == []


def test_bash_without_trailing_glob_still_translates() -> None:
    assert ria._devin_exec_grants("Bash(git status)") == ["Exec(git status)"]


def test_a_granted_file_outside_every_add_dir_is_found() -> None:
    grant = "Edit(//scratch/csp-audit-x/craft_audit.yaml)"
    assert ria._granted_files_outside(grant, ["/work/craft"]) == ["/scratch/csp-audit-x/craft_audit.yaml"]


def test_a_granted_path_inside_an_add_dir_is_not_reported() -> None:
    grant = "Read(//work/craft/**),Edit(//work/craft/**),Edit(//work/prefs/preferences.yml)"
    assert ria._granted_files_outside(grant, ["/work/craft", "/work/prefs"]) == []


def test_no_grant_means_no_outside_files() -> None:
    assert ria._granted_files_outside("", ["/work/craft"]) == []
