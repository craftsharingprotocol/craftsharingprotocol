"""Sanity checks for the shared fixtures in conftest.py themselves.

Kept separate from the per-script test files so a fixture regression fails
here first with an obvious message, instead of surfacing as confusing
failures across every other test module.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import PLUGIN_ROOT, _filtered_system_path, json_payload


def test_devin_rule_preserves_native_subagents_and_cli_bootstrap():
    rule = (PLUGIN_ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert "run_subagent" in rule
    assert "csp craft audit" in rule
    assert "scripts/install_csp_cli.sh" in rule
    assert "/csp:<name>" in rule


def test_fake_cmd_matches_longest_registered_prefix(fake_cmd, bin_dir):
    fake_cmd(
        "csp",
        {
            "config get plugin.craft_hint.enabled": {"stdout": "True\n"},
            "config get": {"stdout": "generic\n"},
            "default": {"exit": 3},
        },
    )
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"

    specific = subprocess.run(  # noqa: S603
        ["csp", "config", "get", "plugin.craft_hint.enabled"], capture_output=True, text=True, env=env
    )
    assert specific.stdout == "True\n"

    generic = subprocess.run(["csp", "config", "get", "other"], capture_output=True, text=True, env=env)  # noqa: S603
    assert generic.stdout == "generic\n"

    unmatched = subprocess.run(["csp", "whatever"], capture_output=True, text=True, env=env)  # noqa: S603
    assert unmatched.returncode == 3


def test_real_csp_is_the_local_checkout(real_csp, real_csp_source):
    path = f"{real_csp.parent}{os.pathsep}{_filtered_system_path()}"
    executable = shutil.which("csp", path=path)
    assert executable is not None
    assert Path(executable).resolve() == real_csp_source.resolve()
    result = subprocess.run(  # noqa: S603
        [executable, "--version"], env={**os.environ, "PATH": path}, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip()


def test_session_start_on_nonexistent_workspace_still_returns_what_claude_code_expects(real_csp, run_script, tmp_path):
    """The real end-to-end case this whole fixture design exists for: Claude Code
    fires SessionStart on every session, including the very first one ever, before
    `csp init` has run -- CSP_WORKSPACE won't even exist on disk yet.

    A Claude Code hook that exits non-zero surfaces as a hook *error* to the user
    (not a status message), so the one hard requirement here is exit 0 no matter
    how incomplete the setup is -- "not fully set up" is a status to report, not a
    hook failure (a genuinely broken/missing `csp` is the only thing that exits
    non-zero; see test_session_start.py::TestCspBinaryMissing). The status line
    is folded into `systemMessage`, which is what actually gets shown to the user
    (see the real "CSP: 2 issue(s) ..." SessionStart banner Claude Code showed at
    the start of this session).
    """
    workspace = tmp_path / ".csp"
    assert not workspace.exists()

    result = run_script(
        "hooks/session_start.sh",
        stdin="{}",
        env={"CSP_WORKSPACE": str(workspace), "CSP_USER_URI": "github.com/test-user"},
    )

    assert result.returncode == 0
    payload = json_payload(result.stdout)
    # Nothing exists yet -> every check id from `csp init plugin --check`
    # (vault, ..., stores.yml) would be flagged missing, but
    # that raw filename list means nothing to a user who's never run /csp:setup,
    # so a bare workspace gets a plain message instead of the itemized one a
    # partially-set-up workspace gets (see test_session_start.py::TestChecklist).
    assert payload["systemMessage"] == "csp plugin: initialization needed: run /csp:setup"
    # No further context to add on a bare workspace -> empty additionalContext,
    # but the JSON block (and its systemMessage) is always emitted.
    assert payload["hookSpecificOutput"]["additionalContext"] == ""


def test_session_start_after_real_init_reports_active_with_valid_hook_json(
    isolated_home, real_csp, run_script, csp_env, csp_workspace, make_store
):
    """A fully initialized workspace reports active with valid SessionStart JSON."""
    import json

    from csp.workflow.init import run_plugin_init, run_workspace_init
    from csp.workspace import Workspace

    ws = Workspace(root=csp_workspace, claude_config_dir=isolated_home / ".claude")
    assert run_workspace_init(ws).success
    assert run_plugin_init(ws).success
    settings = json.loads(ws.claude_settings.read_text())
    settings["plugins"] = ["csp"]
    ws.claude_settings.write_text(json.dumps(settings))
    csp_env["CLAUDE_CONFIG_DIR"] = str(ws.claude_settings.parent)
    make_store("alice/csp-store")

    result = run_script("hooks/session_start.sh", stdin="{}", env=csp_env)

    assert result.returncode == 0
    assert json_payload(result.stdout) == {
        "systemMessage": "csp plugin: active (dev)",
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": "",
        },
    }


@pytest.mark.parametrize(
    "choice,status",
    [
        ("never asked", "setup incomplete; run /csp:setup. Missing: workspace-permissions"),
        ("declined", "active (dev)"),
        ("declined then configured", "active (dev)"),
    ],
)
def test_session_start_respects_the_workspace_permissions_choice(
    isolated_home, real_csp, run_script, csp_env, csp_workspace, choice, status
):
    """Only a user who never answered the optional permissions step is told that setup is incomplete."""
    import json

    from csp.workflow.config import set_value
    from csp.workflow.init import run_plugin_init, run_workspace_init
    from csp.workspace import Workspace

    ws = Workspace(root=csp_workspace, claude_config_dir=isolated_home / ".claude")
    assert run_workspace_init(ws).success
    ws.claude_settings.parent.mkdir(parents=True, exist_ok=True)
    ws.claude_settings.write_text(json.dumps({"plugins": ["csp"]}))
    if choice != "never asked":
        set_value(ws, "plugin.workspace_permissions.enabled", "false")
    if choice == "declined then configured":
        assert run_plugin_init(ws).success
    csp_env["CLAUDE_CONFIG_DIR"] = str(ws.claude_settings.parent)

    result = run_script("hooks/session_start.sh", stdin="{}", env=csp_env)

    assert result.returncode == 0
    assert json_payload(result.stdout)["systemMessage"] == f"csp plugin: {status}"


def test_session_start_includes_the_discover_hint(real_csp, run_script, csp_workspace: Path) -> None:
    """Session start always includes the reminder to check `/csp:discover`."""
    result = run_script(
        "hooks/session_start.sh",
        stdin="{}",
        env={
            "CSP_WORKSPACE": str(csp_workspace),
            "CSP_USER_URI": "github.com/test-user",
            "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT),
        },
    )
    assert result.returncode == 0
    context = json_payload(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "/csp:discover" in context


def test_filtered_system_path_resolves_no_csp_anywhere():
    """Every test that omits `real_csp` depends on this. The plugin's own
    install (`~/.claude/plugins/cache/<marketplace>/csp/<version>/bin`) is on
    PATH for anyone running CSP from Claude Code, so a filter keyed on a fixed
    list of directories silently lets a real CLI through."""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", "command -v csp"],
        env={"PATH": _filtered_system_path()},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, result.stdout


def test_isolated_home_redirects_home_env(isolated_home):
    assert os.environ["HOME"] == str(isolated_home)


def test_isolated_path_excludes_jq_even_though_two_real_jqs_exist_on_this_machine(isolated_path):
    path_no_jq = isolated_path()
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", "command -v jq"], env={"PATH": path_no_jq}, capture_output=True, text=True
    )
    assert result.returncode != 0, result.stdout

    path_with_jq = isolated_path("jq")
    result2 = subprocess.run(  # noqa: S603
        ["bash", "-c", "command -v jq"], env={"PATH": path_with_jq}, capture_output=True, text=True
    )
    assert result2.returncode == 0


def test_setup_skill_may_read_and_save_a_declined_permissions_choice():
    skill = PLUGIN_ROOT / "skills" / "setup"
    header = (skill / "SKILL.md").read_text(encoding="utf-8").splitlines()
    allowed_tools = next(line for line in header if line.startswith("allowed-tools:"))
    steps = (skill / "init.md").read_text(encoding="utf-8")

    for command in (
        "csp config get plugin.workspace_permissions.enabled",
        "csp config set plugin.workspace_permissions.enabled false",
    ):
        assert command in steps
        assert f"Bash({command})" in allowed_tools
