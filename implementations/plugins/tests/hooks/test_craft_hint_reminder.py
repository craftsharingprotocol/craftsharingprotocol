"""Stop hook coverage for conditional craft hint review."""

from __future__ import annotations

import json

import pytest

from conftest import write_config

FINDING = (
    "The root cause was a timeout in the read-only git command. The process died "
    "after creating an index lock, so later writes failed in a different command. "
    "The reusable lesson is to check whether interrupted read-only operations "
    "leave mutable state behind before retrying writes. "
) * 2


REMINDER_ON = "plugin:\n  craft_hint_reminder:\n    enabled: true\n"


def _event(message: str, *, active: bool = False) -> str:
    return json.dumps({"stop_hook_active": active, "last_assistant_message": message})


def test_substantive_finding_requests_review(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    output = payload["hookSpecificOutput"]
    assert output["hookEventName"] == "Stop"
    assert "new craft hint from this turn" in output["additionalContext"]
    assert "session-start format" in output["additionalContext"]
    assert len(output["additionalContext"]) < 250


def test_continuation_does_not_repeat(run_script) -> None:
    result = run_script("hooks/craft_hint_reminder.sh", stdin=_event(FINDING, active=True))
    assert result.returncode == 0
    assert result.stdout == ""


def test_existing_hints_skip_review(run_script) -> None:
    for hints in ("⬣ Craft hint ─────\nOne", "⬣ Craft hint ─────\nOne\n⬣ Craft hint ─────\nTwo"):
        result = run_script("hooks/craft_hint_reminder.sh", stdin=_event(FINDING + "\n" + hints))
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""


def test_hint_in_earlier_turn_does_not_skip_review(
    run_script, real_csp, csp_env, csp_workspace, plugin_root, tmp_path
) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    transcript = tmp_path / "session.jsonl"
    transcript.write_text('{"type":"assistant","message":{"content":[{"type":"text","text":"⬣ Craft hint ─────"}]}}\n')
    event = json.dumps(
        {"stop_hook_active": False, "last_assistant_message": "Done.", "transcript_path": str(transcript)}
    )
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=event,
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )
    assert result.returncode == 0, result.stderr
    assert "new craft hint from this turn" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


def test_short_or_routine_response_requests_review(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    for message in ("Done.", "The work is complete. " * 30):
        result = run_script(
            "hooks/craft_hint_reminder.sh",
            stdin=_event(message),
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )
        assert result.returncode == 0, result.stderr
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "new craft hint from this turn" in context
        assert "only a single ⬡" in context


def test_disabled_feature_is_silent(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON + "  craft_hint:\n    enabled: false\n")
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_reminder_is_off_by_default(run_script, real_csp, csp_env, plugin_root) -> None:
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_config_without_reminder_key_is_silent(run_script, fake_cmd, plugin_root) -> None:
    """A CLI that predates the reminder key reports nothing for it, which must not mean on."""
    fake_cmd("csp", {"--output json config get": {"stdout": '{"plugin": {"craft_hint": {"enabled": true}}}\n'}})
    result = run_script(
        "hooks/craft_hint_reminder.sh", stdin=_event(FINDING), env={"CLAUDE_PLUGIN_ROOT": str(plugin_root)}
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_disabled_reminder_feature_is_silent(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", "plugin:\n  craft_hint_reminder:\n    enabled: false\n")
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_missing_cli_before_initialization_is_silent(run_script) -> None:
    result = run_script("hooks/craft_hint_reminder.sh", stdin=_event(FINDING))
    assert result.returncode == 0
    assert result.stdout == ""


def test_invalid_configuration_surfaces_error(run_script, fake_cmd) -> None:
    fake_cmd("csp", {"--output json config get": {"stdout": "not json\n"}})
    result = run_script("hooks/craft_hint_reminder.sh", stdin=_event(FINDING))
    assert result.returncode == 1
    assert "invalid configuration JSON" in result.stderr


def test_invalid_event_surfaces_error(run_script) -> None:
    result = run_script("hooks/craft_hint_reminder.sh", stdin="not json")
    assert result.returncode == 1
    assert "invalid JSON" in result.stderr


@pytest.mark.parametrize(
    ("stream", "encoding"), [("stdout", "text"), ("stdout", "sdk"), ("stderr", "text"), ("stderr", "raw")]
)
def test_unreadable_configuration_shows_only_the_last_error_line(run_script, fake_cmd, stream, encoding) -> None:
    reason = "CspValidationError: schema_version 3 is newer. Upgrade the CSP CLI."
    error = f"Traceback (most recent call last)\n| frame |\n\n{reason}"
    if encoding != "raw":
        error = json.dumps({"error": {"message": error} if encoding == "sdk" else error})
    response = {"exit": 1, stream: error + "\n"}
    if stream == "stdout":
        response["stderr"] = "Warning: unrelated diagnostic.\n"
    fake_cmd("csp", {"--output json config get": response})
    result = run_script("hooks/craft_hint_reminder.sh", stdin=_event(FINDING))
    assert result.returncode == 1
    assert result.stderr.strip() == f"csp craft_hint Stop hook could not read configuration: {reason}"


def test_headless_session_is_skipped(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    for entrypoint in ("sdk-cli", "sdk-ts", "sdk-py", "claude-code-github-action"):
        result = run_script(
            "hooks/craft_hint_reminder.sh",
            stdin=_event(FINDING),
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root), "CLAUDE_CODE_ENTRYPOINT": entrypoint},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""


def test_headless_session_can_force_the_hook_on(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={
            **csp_env,
            "CLAUDE_PLUGIN_ROOT": str(plugin_root),
            "CLAUDE_CODE_ENTRYPOINT": "sdk-cli",
            "CSP_STOP_HOOKS_HEADLESS": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["hookSpecificOutput"]["hookEventName"] == "Stop"


def test_headless_off_skips_any_launcher(run_script, real_csp, csp_env, csp_workspace, plugin_root) -> None:
    write_config(csp_workspace, "config.yml", REMINDER_ON)
    result = run_script(
        "hooks/craft_hint_reminder.sh",
        stdin=_event(FINDING),
        env={
            **csp_env,
            "CLAUDE_PLUGIN_ROOT": str(plugin_root),
            "CLAUDE_CODE_ENTRYPOINT": "some-other-launcher",
            "CSP_STOP_HOOKS_HEADLESS": "0",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
