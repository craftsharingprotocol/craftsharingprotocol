"""Tests for Claude Code settings persistence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from csp.workspace.providers.claude_settings import (
    REQUIRED_WORKSPACE_TOOLS,
    ensure_workspace_permissions,
    missing_workspace_permissions,
)


def test_workspace_permissions_are_atomic_and_preserve_other_settings(tmp_path: Path, monkeypatch) -> None:
    from csp.workspace.providers import claude_settings

    settings = tmp_path / "claude" / "settings.json"
    settings.parent.mkdir()
    original = {"permissions": {"deny": ["Bash(rm *)"]}, "sandbox": {"network": {"allowedDomains": ["example.com"]}}}
    settings.write_text(json.dumps(original))
    writes = []
    write = claude_settings.write_text_atomic

    def record(path, content):
        writes.append(path)
        write(path, content)

    monkeypatch.setattr(claude_settings, "write_text_atomic", record)
    assert ensure_workspace_permissions(settings, "~/.csp")
    data = json.loads(settings.read_text())
    assert data == {
        "permissions": {"deny": ["Bash(rm *)"], "allow": ["Read(~/.csp/**)", "Edit(~/.csp/**)"]},
        "sandbox": {"network": {"allowedDomains": ["example.com"]}, "filesystem": {"allowWrite": ["~/.csp"]}},
    }
    assert writes == [settings]
    before = settings.read_bytes()
    assert not ensure_workspace_permissions(settings, "~/.csp")
    assert settings.read_bytes() == before
    assert writes == [settings]


@pytest.mark.parametrize(
    "original",
    [
        "broken: [",
        "[]",
        '{"sandbox": []}',
        '{"sandbox": {"filesystem": []}}',
        '{"sandbox": {"filesystem": {"allowWrite": "~/.csp"}}}',
        '{"permissions": []}',
        '{"permissions": {"allow": [1]}}',
    ],
)
def test_workspace_permissions_reject_invalid_settings_without_partial_write(tmp_path: Path, original: str) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(original)
    with pytest.raises(ValueError):
        ensure_workspace_permissions(settings, "~/.csp")
    assert settings.read_text() == original


def test_workspace_permissions_reject_empty_path_without_creating_settings(tmp_path: Path) -> None:
    settings = tmp_path / "claude" / "settings.json"
    with pytest.raises(ValueError, match="workspace path"):
        ensure_workspace_permissions(settings, "   ")
    assert not settings.parent.exists()


def test_missing_workspace_permissions_does_not_create_settings(tmp_path: Path) -> None:
    settings = tmp_path / "claude" / "settings.json"
    assert missing_workspace_permissions(settings, "~/.csp") == [
        *REQUIRED_WORKSPACE_TOOLS,
        "sandbox.filesystem.allowWrite",
    ]
    assert not settings.parent.exists()


@pytest.mark.parametrize(
    "rules,write_path,workspace,missing",
    [
        (["Read(~/.csp/**)", "Edit(~/.csp/**)"], "~/.csp", "~/.csp", []),
        (["Read", "Write", "Glob"], "~", "~/.csp", []),
        (["Read(~/**)", "Edit(~/**)"], "~", "~/.csp", []),
        (
            ["Read(~/.other/**)", "Edit(~/.other/**)"],
            "~/.other",
            "~/.csp",
            [*REQUIRED_WORKSPACE_TOOLS, "sandbox.filesystem.allowWrite"],
        ),
        (
            ["Read(~/.csp/vault/**)", "Edit(~/.csp/vault/**)"],
            "~/.csp/vault",
            "~/.csp",
            [*REQUIRED_WORKSPACE_TOOLS, "sandbox.filesystem.allowWrite"],
        ),
        (["Read", "Glob(~/.csp/**)", "Write(~/.csp/**)"], "~/.csp", "~/.csp", ["Write", "Glob"]),
        (["Read(~/.csp/**)"], "~/.csp", "~/.csp", ["Write"]),
        (["Read", "Write", "Glob"], "", "~/.csp", ["sandbox.filesystem.allowWrite"]),
    ],
)
def test_missing_workspace_permissions_respects_selected_scope(tmp_path, rules, write_path, workspace, missing) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"permissions": {"allow": rules}, "sandbox": {"filesystem": {"allowWrite": [write_path]}}})
    )
    before = settings.read_bytes()
    assert missing_workspace_permissions(settings, workspace) == missing
    assert settings.read_bytes() == before


def test_workspace_permissions_accept_absolute_grants_for_home_relative_workspace(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    settings = tmp_path / "settings.json"
    ensure_workspace_permissions(settings, str(tmp_path / ".csp"))
    assert missing_workspace_permissions(settings, "~/.csp") == []


@pytest.mark.parametrize("original", ["[]", "broken: [", '{"permissions": []}', '{"sandbox": []}'])
def test_missing_workspace_permissions_handles_malformed_settings(tmp_path, original) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(original)
    assert missing_workspace_permissions(settings, "~/.csp") == [
        *REQUIRED_WORKSPACE_TOOLS,
        "sandbox.filesystem.allowWrite",
    ]
    assert settings.read_text() == original


def test_workspace_outside_home_gets_filesystem_absolute_tool_rules(tmp_path) -> None:
    settings = tmp_path / "settings.json"
    workspace = "/srv/csp/workspace"

    assert ensure_workspace_permissions(settings, workspace)

    data = json.loads(settings.read_text())
    assert data["permissions"]["allow"] == ["Read(//srv/csp/workspace/**)", "Edit(//srv/csp/workspace/**)"]
    assert data["sandbox"]["filesystem"]["allowWrite"] == [workspace]
    assert missing_workspace_permissions(settings, workspace) == []


def test_single_slash_tool_rules_do_not_cover_an_absolute_workspace(tmp_path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Read(/srv/csp/workspace/**)", "Edit(/srv/csp/workspace/**)"]},
                "sandbox": {"filesystem": {"allowWrite": ["/srv/csp/workspace"]}},
            }
        )
    )

    assert missing_workspace_permissions(settings, "/srv/csp/workspace") == list(REQUIRED_WORKSPACE_TOOLS)


def test_a_filesystem_root_tool_rule_covers_any_workspace(tmp_path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Read(//**)", "Edit(//**)"]},
                "sandbox": {"filesystem": {"allowWrite": ["/"]}},
            }
        )
    )

    assert missing_workspace_permissions(settings, "/srv/csp/workspace") == []
