"""Tests for implementations/plugins/csp/hooks/check_latest_release.sh.

The actual check (channel/version/host resolution, the GitHub API call, 24h
caching) lives in `csp status latest-release` (see
implementations/clients/cli/src/csp/workflow/plugin_release.py, tested directly in
implementations/clients/cli/tests/unit/test_plugin_release.py). This hook is a thin presentation
wrapper, so these tests stub `csp` itself via `fake_cmd` rather than `gh` --
no `real_csp` needed.
"""

from __future__ import annotations

import json


def _csp_stub(fake_cmd, *, response: dict):
    return fake_cmd("csp", {"--output json status latest-release": {"stdout": json.dumps(response) + "\n"}})


def test_prints_upgrade_message_when_behind(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": True,
            "reason": "",
            "channel": "release",
            "installed_version": "0.5.0",
            "latest_version": "0.6.0",
            "update_available": True,
            "repo": "github.com/craftsharingprotocol/craftsharingprotocol",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert "v0.5.0 installed" in payload["systemMessage"]
    assert "v0.6.0 available" in payload["systemMessage"]
    assert "Run in a terminal (not this chat)" in payload["systemMessage"]
    assert "claude plugin marketplace update craft-sharing-protocol" in payload["systemMessage"]
    assert "claude plugin update csp@craft-sharing-protocol" in payload["systemMessage"]
    assert "/reload-plugins" in payload["systemMessage"]
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert payload["hookSpecificOutput"]["additionalContext"] == payload["systemMessage"]


def test_prints_up_to_date_message_when_current(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": True,
            "reason": "",
            "channel": "release",
            "installed_version": "0.6.0",
            "latest_version": "0.6.0",
            "update_available": False,
            "repo": "github.com/craftsharingprotocol/craftsharingprotocol",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["systemMessage"] == "csp plugin: v0.6.0 (latest)"


def test_silent_when_not_checked(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": False,
            "reason": "channel",
            "channel": "canary",
            "installed_version": "",
            "latest_version": "",
            "update_available": False,
            "repo": "",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_prints_version_on_dev_channel(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": False,
            "reason": "channel",
            "channel": "dev",
            "installed_version": "0.13.4",
            "latest_version": "",
            "update_available": False,
            "repo": "",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["systemMessage"] == "csp plugin: v0.13.4 (dev)"
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert payload["hookSpecificOutput"]["additionalContext"] == payload["systemMessage"]


def test_prints_installed_version_when_release_check_failed(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": False,
            "reason": "network",
            "channel": "release",
            "installed_version": "0.15.0",
            "latest_version": "",
            "update_available": False,
            "repo": "github.com/craftsharingprotocol/craftsharingprotocol",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["systemMessage"] == "csp plugin: v0.15.0"
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert payload["hookSpecificOutput"]["additionalContext"] == payload["systemMessage"]


def test_silent_on_release_channel_without_installed_version(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": False,
            "reason": "plugin.json unreadable",
            "channel": "release",
            "installed_version": "",
            "latest_version": "",
            "update_available": False,
            "repo": "",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_silent_on_dev_channel_without_installed_version(run_script, fake_cmd):
    _csp_stub(
        fake_cmd,
        response={
            "checked": False,
            "reason": "plugin.json unreadable",
            "channel": "dev",
            "installed_version": "",
            "latest_version": "",
            "update_available": False,
            "repo": "",
        },
    )

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_silent_without_csp_on_path(run_script):
    # Deliberately no fake_cmd("csp", ...): PATH has no csp at all.
    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_silent_when_csp_command_fails(run_script, fake_cmd):
    fake_cmd("csp", {"default": {"exit": 1, "stderr": "boom\n"}})

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_silent_when_csp_outputs_invalid_json(run_script, fake_cmd):
    fake_cmd("csp", {"--output json status latest-release": {"stdout": "not json\n"}})

    result = run_script("hooks/check_latest_release.sh")

    assert result.returncode == 0
    assert result.stdout.strip() == ""
