"""Stop hook coverage for the line crediting the crafts used in a turn."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from csp.workspace.providers.analytics_events_fs import AnalyticsEventsFileSystemProvider

from conftest import write_config

PROMPT = {
    "type": "user",
    "timestamp": "2026-10-22T15:36:00.428Z",
    "isSidechain": False,
    "message": {"role": "user", "content": [{"type": "text", "text": "do the thing"}]},
}


@pytest.fixture
def session(csp_workspace: Path, tmp_path: Path) -> Path:
    """A vault craft used in `sess-1` after the prompt below, and that session's transcript."""
    from csp.formats.craft_loaded import CraftLoadedAttributes, CraftLoadedEvent
    from csp.workspace import Workspace
    from csp_sdk.client.state import FileIndexState
    from csp_sdk.model import CraftUri, StoreUri, UserUri
    from csp_sdk.model.index import RevisionPublication
    from csp_sdk.model.publication import select_revision
    from csp_sdk.model.revision import File, RevisionFiles, complete_authored_revision

    ws = Workspace(root=csp_workspace)
    uri = CraftUri(StoreUri("csp+https://github.com/alice/team-store"), "craft_3ry5622s1j9ptv7b1swjq1y9qd")
    document = (
        "---\nname: retry-with-backoff\ndescription: Bounded retries.\nkinds: [procedure]\n"
        "applicability_contexts: [An API fails transiently.]\n---\nUse backoff.\n"
    )
    revision = complete_authored_revision(
        RevisionFiles((File("CRAFT.md", document.encode()),)),
        identity=uri.id,
        by="github.com/alice",
        at="2026-07-01T00:00:00.000Z",
        environment={"csp.client.name": "cli", "csp.client.version": "0.14.0"},
    )
    index = select_revision(
        uri.store,
        None,
        revision,
        RevisionPublication("2026-07-02T00:00:00.000Z", UserUri("github.com/alice"), None, None),
    )
    fetched = ws.fetched_fs_provider()
    FileIndexState(fetched.directory / "index").accept(uri.store, index)
    fetched.materialize(uri.id, revision.digest, revision.files.files)
    AnalyticsEventsFileSystemProvider(ws.analytics_dir, "csp.craft.loaded").append(
        CraftLoadedEvent(
            event_id="evt_" + "a" * 32,
            timestamp="2026-10-22T15:37:00.000Z",
            attributes=CraftLoadedAttributes.model_validate(
                {
                    "csp.craft.uri": str(CraftUri(uri.store, uri.id, revision.digest)),
                    "csp.craft.id": uri.id,
                    "gen_ai.conversation.id": "sess-1",
                }
            ),
        )
    )
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(json.dumps(PROMPT) + "\n")
    return transcript


def _event(transcript: Path, *, message: str = "Done.", active: bool = False, session_id: str = "sess-1") -> str:
    return json.dumps(
        {
            "session_id": session_id,
            "transcript_path": str(transcript),
            "stop_hook_active": active,
            "last_assistant_message": message,
        }
    )


def _run(run_script, csp_env, plugin_root, stdin: str):
    return run_script(
        "hooks/craft_used_notice.sh", stdin=stdin, env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)}
    )


def test_used_craft_is_credited(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = _run(run_script, csp_env, plugin_root, _event(session))

    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "Stop"
    assert output["additionalContext"].endswith(
        "⬡ Craft used: retry-with-backoff · credited creator @alice via alice/team-store"
    )


def test_no_craft_used_this_turn_is_silent(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = _run(run_script, csp_env, plugin_root, _event(session, session_id="another-session"))

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_continuation_does_not_repeat(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = _run(run_script, csp_env, plugin_root, _event(session, active=True))
    assert result.returncode == 0
    assert result.stdout == ""


def test_response_that_already_credits_is_left_alone(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = _run(run_script, csp_env, plugin_root, _event(session, message="Done.\n⬡ Craft used: retry-with-backoff"))
    assert result.returncode == 0
    assert result.stdout == ""


def test_disabled_feature_is_silent(run_script, real_csp, csp_env, csp_workspace, plugin_root, session) -> None:
    write_config(csp_workspace, "config.yml", "plugin:\n  craft_used_notice:\n    enabled: false\n")
    result = _run(run_script, csp_env, plugin_root, _event(session))

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_host_without_a_transcript_is_silent(run_script, real_csp, csp_env, plugin_root) -> None:
    result = _run(run_script, csp_env, plugin_root, json.dumps({"stop_hook_active": False}))
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_missing_cli_before_initialization_is_silent(run_script) -> None:
    result = run_script("hooks/craft_used_notice.sh", stdin=json.dumps({"stop_hook_active": False}))
    assert result.returncode == 0
    assert result.stdout == ""


def test_invalid_configuration_surfaces_error(run_script, fake_cmd) -> None:
    fake_cmd("csp", {"--output json config get": {"stdout": "not json\n"}})
    result = run_script("hooks/craft_used_notice.sh", stdin=json.dumps({"stop_hook_active": False}))
    assert result.returncode == 1
    assert "invalid configuration JSON" in result.stderr


def test_failed_lookup_surfaces_error(run_script, fake_cmd) -> None:
    fake_cmd(
        "csp",
        {"--output json config get": {"stdout": "{}\n"}, "sessions attribution": {"exit": 1}},
    )
    stdin = json.dumps({"session_id": "s", "transcript_path": "/nowhere", "stop_hook_active": False})
    result = run_script("hooks/craft_used_notice.sh", stdin=stdin)
    assert result.returncode == 1
    assert "could not look up" in result.stderr


def test_invalid_event_surfaces_error(run_script) -> None:
    result = run_script("hooks/craft_used_notice.sh", stdin="not json")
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
    result = run_script("hooks/craft_used_notice.sh", stdin=json.dumps({"stop_hook_active": False}))
    assert result.returncode == 1
    assert result.stderr.strip() == f"csp craft_used_notice Stop hook could not read configuration: {reason}"


def test_headless_session_is_skipped(run_script, real_csp, csp_env, plugin_root, session) -> None:
    for entrypoint in ("sdk-cli", "sdk-ts", "sdk-py", "claude-code-github-action"):
        result = run_script(
            "hooks/craft_used_notice.sh",
            stdin=_event(session),
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root), "CLAUDE_CODE_ENTRYPOINT": entrypoint},
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""


def test_headless_session_can_force_the_hook_on(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = run_script(
        "hooks/craft_used_notice.sh",
        stdin=_event(session),
        env={
            **csp_env,
            "CLAUDE_PLUGIN_ROOT": str(plugin_root),
            "CLAUDE_CODE_ENTRYPOINT": "sdk-cli",
            "CSP_STOP_HOOKS_HEADLESS": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    assert "⬡ Craft used:" in json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


def test_headless_off_skips_any_launcher(run_script, real_csp, csp_env, plugin_root, session) -> None:
    result = run_script(
        "hooks/craft_used_notice.sh",
        stdin=_event(session),
        env={
            **csp_env,
            "CLAUDE_PLUGIN_ROOT": str(plugin_root),
            "CLAUDE_CODE_ENTRYPOINT": "some-other-launcher",
            "CSP_STOP_HOOKS_HEADLESS": "0",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
