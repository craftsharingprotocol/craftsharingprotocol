"""Tests for implementations/plugins/csp/hooks/session_start.sh.

Prefers the real `csp` CLI (see conftest.py) over hand-written stubs for
every check that depends on the CLI's actual output shape (store list,
config get) -- that's the surface that broke before (see
"fix stale store list/whoami field references in scripts"). `fake_cmd` is
reserved for things the real CLI can't stand in for here, such as a slow call.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest

from conftest import PLUGIN_ROOT, write_config


def _json_payload(stdout: str) -> dict:
    """Parse the `jq -n` JSON block out of stdout.

    session_start.sh's status line ("csp plugin: active" or "csp plugin:
    setup incomplete; ...") is folded into this JSON's `systemMessage` field rather than
    echoed separately, so on the success path stdout is just this block.
    `.index("{")` still guards against any incidental leading output.
    """
    return json.loads(stdout[stdout.index("{") :])


_CSP_INTRO = (PLUGIN_ROOT / "prompts" / "csp-intro.md").read_text().rstrip("\n")


def _copy_intro_templates(plugin_root: Path) -> None:
    shutil.copy2(PLUGIN_ROOT / "prompts" / "csp-intro.md", plugin_root / "prompts" / "csp-intro.md")


def _without_intro(ctx: str) -> str:
    """Strip the leading CSP orientation line, present whenever there's
    anything else in `additionalContext` to introduce, so tests that pin the
    exact remaining content don't have to hard-code this line everywhere."""
    prefix = _CSP_INTRO + "\n\n"
    return ctx[len(prefix) :] if ctx.startswith(prefix) else ctx


@pytest.fixture(autouse=True)
def isolated_claude_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-settings"))


def _init_vault(csp_workspace: Path) -> Path:
    from csp.workflow.init import run_plugin_init, run_workspace_init
    from csp.workspace import Workspace

    ws = Workspace(root=csp_workspace)
    assert run_workspace_init(ws).success
    assert run_plugin_init(ws).success
    settings = json.loads(ws.claude_settings.read_text())
    settings["plugins"] = ["csp"]
    ws.claude_settings.write_text(json.dumps(settings))
    return ws.vault.root


class TestChecklist:
    """The session hook uses the local initialization checklist."""

    def test_all_checks_pass_reports_active(self, real_csp, run_script, csp_env, csp_workspace, make_store):
        _init_vault(csp_workspace)
        make_store("alice/csp-store")

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
        )

        assert result.returncode == 0
        assert "csp plugin: active" in result.stdout
        assert "setup incomplete" not in result.stdout

    def test_reports_missing_paths_by_name(self, real_csp, run_script, csp_env, csp_workspace):
        _init_vault(csp_workspace)
        shutil.rmtree(csp_workspace / "vault" / "data" / "analytics")

        result = run_script("hooks/session_start.sh", stdin="{}", env=csp_env)

        assert result.returncode == 0
        assert "csp plugin: setup incomplete; run /csp:setup. Missing: " in result.stdout
        assert "analytics-dir" in result.stdout
        assert "published-profile" not in result.stdout

    def test_local_workspace_without_stores_is_active(self, real_csp, run_script, csp_env, csp_workspace):
        _init_vault(csp_workspace)

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
        )

        assert result.returncode == 0
        assert "csp plugin: active" in result.stdout
        assert "setup incomplete" not in result.stdout

    def test_an_enabled_choice_from_an_older_notice_asks_for_review(self, real_csp, run_script, csp_env, csp_workspace):
        from csp.workflow.init import run_workspace_init
        from csp.workspace import Workspace

        ws = Workspace(root=csp_workspace)
        assert run_workspace_init(ws, telemetry=True).success
        provider = ws.config_fs_provider()
        config = provider.load()
        provider.save(config.model_copy(update={"telemetry": config.telemetry.model_copy(update={"notice": None})}))

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
        )

        assert result.returncode == 0
        assert "telemetry is off until you review its notice: run /csp:setup" in result.stdout

    def test_a_current_choice_adds_no_telemetry_message(self, real_csp, run_script, csp_env, csp_workspace):
        from csp.workflow.init import run_workspace_init
        from csp.workspace import Workspace

        assert run_workspace_init(Workspace(root=csp_workspace), telemetry=True).success

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
        )

        assert result.returncode == 0
        assert "telemetry is off" not in result.stdout

    def test_findings_init_cannot_repair_do_not_ask_for_init(self, real_csp, run_script, csp_env, csp_workspace):
        from csp.workflow.init import run_plugin_init, run_workspace_init
        from csp.workspace import Workspace

        ws = Workspace(root=csp_workspace)
        assert run_workspace_init(ws).success
        assert run_plugin_init(ws).success

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT)}
        )

        assert result.returncode == 0
        assert "csp plugin: active" in result.stdout
        assert "unresolved: hook-enabled" in result.stdout
        assert "setup incomplete" not in result.stdout

    def test_a_scratch_plugin_dir_satisfies_hook_enabled(self, real_csp, run_script, csp_env, csp_workspace):
        from csp.workflow.init import run_plugin_init, run_workspace_init
        from csp.workspace import Workspace

        ws = Workspace(root=csp_workspace)
        assert run_workspace_init(ws).success
        assert run_plugin_init(ws).success

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), "CSP_PLUGIN_DIR": str(PLUGIN_ROOT)},
        )

        assert result.returncode == 0
        assert "csp plugin: active" in result.stdout
        assert "unresolved: hook-enabled" not in result.stdout

    def test_reports_plain_message_on_a_bare_workspace(self, real_csp, run_script, csp_env, csp_workspace):
        """A workspace without a vault needs initialization."""
        result = run_script("hooks/session_start.sh", stdin="{}", env=csp_env)

        assert result.returncode == 0
        assert '"systemMessage": "csp plugin: initialization needed: run /csp:setup"' in result.stdout
        assert "Missing:" not in result.stdout
        assert "loaded in context" not in result.stdout
        for check_id in (
            "vault",
            "PROFILE.md",
            "stores.yml",
            "analytics-dir",
            "published-store",
            "published-profile",
        ):
            assert check_id not in result.stdout


class TestReadinessReports:
    @pytest.mark.parametrize("finding", ["vault", "workspace-permissions"])
    def test_not_ready_is_not_a_cli_failure_or_repair_request(self, bin_dir, run_script, tmp_path, finding):
        fix = "csp init workspace" if finding == "vault" else "csp init plugin"
        report = {"ready": False, "findings": [{"id": finding, "message": "Setup needed", "fix_command": fix}]}
        calls = tmp_path / "calls"
        csp = bin_dir / "csp"
        csp.write_text(
            f"""#!/bin/bash
printf '%s\\n' "$*" >> {shlex.quote(str(calls))}
case "$*" in
    "--output json init plugin --check")
        printf '%s' {shlex.quote(json.dumps(report))}
        exit 1
        ;;
    "--output json config get") printf '%s' '{{}}' ;;
    "--channel") printf '%s' 'release' ;;
    *) exit 9 ;;
esac
"""
        )
        csp.chmod(0o755)
        workspace = tmp_path / "workspace"
        plugin_root = tmp_path / "plugin"
        manifest = plugin_root / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text('{"version":"9.9.9"}')
        installer = plugin_root / "scripts" / "install_csp_cli.sh"
        installer.parent.mkdir()
        installer.touch()

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(workspace), "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0, result.stderr
        message = _json_payload(result.stdout)["systemMessage"]
        assert "setup status unknown" not in message
        assert "initialization needed" in message if finding == "vault" else "setup incomplete" in message
        commands = calls.read_text().splitlines()
        assert commands.count("--output json init plugin --check") == 1
        assert "--output json --version --verbose" not in commands
        log = workspace / "logs" / "session_start_err.log"
        assert not log.exists() or "failed (exit " not in log.read_text()

    @pytest.mark.parametrize(
        "report,code",
        [("{}", 0), ("not json", 1), ('{"ready":true,"findings":[]}', 1), ('{"ready":false,"findings":[]}', 1)],
    )
    def test_invalid_reports_do_not_claim_readiness(self, fake_cmd, run_script, tmp_path, report, code):
        fake_cmd(
            "csp",
            {
                "--output json init plugin --check": {"exit": code, "stdout": report},
                "--output json config get": {"stdout": "{}"},
                "--channel": {"stdout": "release"},
                "default": {"exit": 1},
            },
        )

        result = run_script("hooks/session_start.sh", stdin="{}", env={"CSP_WORKSPACE": str(tmp_path / "workspace")})

        assert result.returncode == 0, result.stderr
        assert "setup status unknown" in _json_payload(result.stdout)["systemMessage"]


class TestChannelBanner:
    """The banner labels the canary/dev release channels explicitly; a
    stable release install stays unadorned (only the exceptional channels are
    worth flagging). The version number itself is no longer shown here at
    all -- that's check_latest_release.sh's job now, to avoid showing it
    twice. See `PluginsFileSystemProvider.channel`."""

    def _setup(self, csp_workspace: Path, make_store) -> None:  # noqa: ANN001
        _init_vault(csp_workspace)
        make_store("alice/csp-store")

    def test_canary_channel_is_labeled(self, real_csp, run_script, csp_env, csp_workspace, make_store, tmp_path):
        self._setup(csp_workspace, make_store)
        plugin_root = tmp_path / "csp-canary" / "0.12.0"
        plugin_root.mkdir(parents=True)

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)}
        )

        assert result.returncode == 0
        assert "csp plugin: active (canary)" in result.stdout

    def test_dev_channel_is_labeled(self, real_csp, run_script, csp_env, csp_workspace, make_store, tmp_path):
        self._setup(csp_workspace, make_store)
        plugin_root = tmp_path / "csp-dev" / "0.12.0"
        plugin_root.mkdir(parents=True)

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)}
        )

        assert result.returncode == 0
        assert "csp plugin: active (dev)" in result.stdout

    def test_release_channel_stays_unlabeled(self, real_csp, run_script, csp_env, csp_workspace, make_store, tmp_path):
        self._setup(csp_workspace, make_store)
        plugin_root = tmp_path / "csp" / "0.12.0"
        plugin_root.mkdir(parents=True)

        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)}
        )

        assert result.returncode == 0
        assert "csp plugin: active" in result.stdout
        assert "(release)" not in result.stdout
        assert "(canary)" not in result.stdout
        assert "(dev)" not in result.stdout


class TestCspBinaryMissing:
    """An absent CLI is an onboarding state with actionable hook output."""

    def test_returns_initialization_system_message(self, run_script, tmp_path):
        # Deliberately no `real_csp` fixture: PATH has no csp at all (fake_cmd
        # isn't used either -- this is testing genuine absence, not a stub).
        workspace = tmp_path / ".csp"

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(workspace)},
        )

        assert result.returncode == 0
        assert result.stderr == ""
        assert _json_payload(result.stdout) == {
            "systemMessage": "csp plugin: installed, initialization needed: run /csp:setup",
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "",
            },
        }

    def test_does_not_log_expected_onboarding_state(self, run_script, tmp_path):
        workspace = tmp_path / ".csp"

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(workspace)},
        )

        assert result.returncode == 0
        assert not workspace.exists()


class TestCrashingCliPreservesEnvironment:
    def test_reports_the_cause_without_replacing_the_cli(self, fake_cmd, run_script, tmp_path):
        fake_cmd("csp", {"default": {"exit": 1, "stdout": '{"error":"ModuleNotFoundError: No module named x"}'}})
        plugin_root = tmp_path / "csp/1.2.3"
        (plugin_root / ".claude-plugin").mkdir(parents=True)
        (plugin_root / ".claude-plugin/plugin.json").write_text('{"version":"1.2.3"}')
        installer = plugin_root / "scripts/install_csp_cli.sh"
        installer.parent.mkdir()
        marker = tmp_path / "replaced"
        installer.write_text(f"#!/bin/bash\ntouch '{marker}'\n")

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(tmp_path / ".csp"), "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        message = _json_payload(result.stdout)["systemMessage"]
        assert "setup status unknown" in message
        assert "ModuleNotFoundError: No module named x" in message
        assert "installation details are unavailable" in result.stderr
        assert not marker.exists()


class TestReadinessCheckCrashKeepsTheHintPrompts:
    """`csp init plugin --check` crashing (as opposed to `csp` being
    entirely missing) means the hook can't tell "fully set up" from "not fully
    set up", so it must not report the plugin as active. It also must not exit
    non-zero: Claude Code discards a failed hook's context, which loses the
    craft hint prompt for the whole session. The unknown status goes in the
    visible `systemMessage` instead.

    The crash usually comes with `config get` failing too (both calls hit a
    CLI being reinstalled), so the stub fails every call."""

    def _run(self, fake_cmd, run_script, tmp_path):
        workspace = tmp_path / ".csp"
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("## Craft Hint\nRemember to capture this.")
        fake_cmd(
            "csp",
            {
                "--output json init plugin --check": {"exit": 3, "stderr": "boom\n"},
                "default": {"exit": 1},
            },
        )
        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(workspace), "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )
        return workspace, result

    def test_reports_unknown_status_and_still_delivers_the_hint(self, fake_cmd, run_script, tmp_path):
        _, result = self._run(fake_cmd, run_script, tmp_path)

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert "setup status unknown" in payload["systemMessage"]
        assert "active" not in payload["systemMessage"]
        assert "Remember to capture this." in payload["hookSpecificOutput"]["additionalContext"]

    def test_failure_is_logged(self, fake_cmd, run_script, tmp_path):
        workspace, _ = self._run(fake_cmd, run_script, tmp_path)

        log_file = workspace / "logs" / "session_start_err.log"
        assert log_file.exists()
        assert "csp init plugin --check failed (exit 3)" in log_file.read_text()


def _slow_channel(fake_cmd, tmp_path: Path, body: str, slow_secs: int) -> tuple[Path, dict[str, str]]:
    """Run the hook with a `csp --channel` call that executes `body`."""
    stub = fake_cmd(
        "csp",
        {
            "--output json init plugin --check": {"stdout": '{"findings":[],"ready":true}\n'},
            "--output json config get": {"stdout": "{}\n"},
            "--version": {"stdout": "9.9.9\n"},
            "default": {"exit": 1},
        },
    )
    real = stub.with_name("csp-stub")
    stub.rename(real)
    stub.write_text(f'#!/bin/bash\nif [ "${{1:-}}" = "--channel" ]; then\n{body}\nfi\nexec "{real}" "$@"\n')
    stub.chmod(0o755)
    workspace = tmp_path / ".csp"
    (workspace / "vault").mkdir(parents=True)
    plugin_root = tmp_path / "plugin"
    (plugin_root / "scripts").mkdir(parents=True)
    return workspace, {
        "CSP_WORKSPACE": str(workspace),
        "CLAUDE_PLUGIN_ROOT": str(plugin_root),
        "CSP_SESSION_START_SLOW_SECS": str(slow_secs),
    }


class TestSlowRunTiming:
    """A hook cancelled at its timeout leaves no trace of its own, so slow runs
    log per-step timings to the same failure log."""

    def test_fast_run_logs_nothing(self, fake_cmd, run_script, tmp_path):
        workspace, env = _slow_channel(fake_cmd, tmp_path, "true", slow_secs=3600)

        result = run_script("hooks/session_start.sh", stdin="{}", env=env)

        assert result.returncode == 0
        assert not (workspace / "logs" / "session_start_err.log").exists()

    def test_finished_run_logs_step_timings(self, fake_cmd, run_script, tmp_path):
        workspace, env = _slow_channel(fake_cmd, tmp_path, "true", slow_secs=0)

        result = run_script("hooks/session_start.sh", stdin="{}", env=env)

        assert result.returncode == 0
        log = (workspace / "logs" / "session_start_err.log").read_text()
        assert "finished after" in log
        assert re.search(r"\bchannel=\d+s\b", log)

    def test_terminated_run_logs_the_step_it_was_in(self, fake_cmd, bin_dir, tmp_path):
        started = tmp_path / "channel-started"
        body = f"sleep 30 &\ntouch {shlex.quote(str(started))}\nwait"
        workspace, env = _slow_channel(fake_cmd, tmp_path, body, slow_secs=3600)
        script = Path(__file__).resolve().parents[2] / "csp" / "hooks" / "session_start.sh"
        proc = subprocess.Popen(  # noqa: S603
            ["bash", str(script)],  # noqa: S607
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **env},
            start_new_session=True,
        )
        try:
            assert proc.stdin is not None
            with proc.stdin:
                proc.stdin.write(b"{}")
            deadline = time.monotonic() + 15
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert started.exists(), "channel step did not start within 15 seconds"

            os.killpg(proc.pid, signal.SIGTERM)
            assert proc.wait(timeout=10) == 128 + signal.SIGTERM
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)

        log = (workspace / "logs" / "session_start_err.log").read_text()
        assert "terminated after" in log
        assert "finished after" not in log
        assert "channel=" in log


def test_code_version_change_does_not_run_release_scripts(fake_cmd, run_script, tmp_path):
    workspace, env = _slow_channel(fake_cmd, tmp_path, "true", slow_secs=3600)
    version = workspace / ".version"
    version.write_text("0.0.1")
    plugin_root = Path(env["CLAUDE_PLUGIN_ROOT"])
    (plugin_root / ".claude-plugin").mkdir()
    (plugin_root / ".claude-plugin" / "plugin.json").write_text('{"version":"9.9.9"}')
    marker = workspace / "release-script-ran"
    (plugin_root / "scripts" / "migrate.sh").write_text(f'#!/bin/bash\ntouch "{marker}"\nexit 19\n')

    result = run_script("hooks/session_start.sh", stdin="{}", env=env)

    assert result.returncode == 0
    assert _json_payload(result.stdout)["systemMessage"] == "csp plugin: active"
    assert version.read_text() == "0.0.1"
    assert not marker.exists()


class TestNoJqBinary:
    """`jq` missing is distinct from `csp` missing: the background `csp` calls
    still run and succeed (jq isn't involved in making them), so
    `_setup_json`/`_config_json` hold real data -- it's every subsequent
    *parse* of that data, plus the two explicit `command -v jq` gates (session
    cache, final JSON emission), that degrade.

    Plain PATH-directory filtering can't simulate this reliably (macOS ships
    jq at both /usr/bin and /opt/homebrew/bin), hence `isolated_path`.
    """

    def test_no_json_output_ever_even_with_real_content_to_report(
        self, isolated_path, real_csp_source, run_script, tmp_path
    ):
        workspace = tmp_path / ".csp"
        (workspace / "vault").mkdir(parents=True)
        (workspace / "vault" / "crafts_index.md").write_text("SOME CRAFTS")
        path_without_jq = isolated_path(csp=real_csp_source)

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"PATH": path_without_jq, "CSP_WORKSPACE": str(workspace)},
        )

        # `csp` itself ran fine (jq isn't needed to invoke it), so this isn't
        # the fatal "setup check crashed" path -- it's the final `command -v
        # jq` gate skipping the entire output block, so there's no stdout at
        # all (the status message, folded into `systemMessage`, has nowhere
        # left to go without jq to build the JSON).
        assert result.returncode == 0
        assert result.stdout == ""


class TestResilientToBadStdin:
    """Claude Code always sends well-formed JSON, but the hook must not
    depend on that: `set -euo pipefail` is active, so anything that raises an
    uncaught error here aborts the whole hook non-zero (a Claude Code hook
    *error*, not a status message)."""

    def test_malformed_json_stdin_does_not_crash(self, real_csp, run_script, csp_workspace):
        result = run_script(
            "hooks/session_start.sh",
            stdin="not valid json at all {{{",
            env={"CSP_WORKSPACE": str(csp_workspace), "CSP_USER_URI": "github.com/test-user"},
        )
        assert result.returncode == 0
        assert "csp plugin: initialization needed: run /csp:setup" in result.stdout

    def test_completely_empty_stdin_does_not_crash(self, real_csp, run_script, csp_workspace):
        result = run_script(
            "hooks/session_start.sh",
            stdin="",
            env={"CSP_WORKSPACE": str(csp_workspace), "CSP_USER_URI": "github.com/test-user"},
        )
        assert result.returncode == 0
        assert "csp plugin: initialization needed: run /csp:setup" in result.stdout


class TestSavedCraftsNotInjected:
    @pytest.mark.parametrize("enabled", [None, False, True])
    @pytest.mark.parametrize("status", ["private", "imported"])
    def test_saved_crafts_are_not_injected(
        self,
        real_csp,
        run_script,
        csp_env,
        csp_workspace,
        write_real_craft,
        real_csp_source,
        enabled,
        status,
    ):
        _init_vault(csp_workspace)
        write_real_craft("saved-craft")
        (csp_workspace / "vault" / "crafts_index.md").write_text(
            f"[CSP Saved & Imported Crafts]|root: {csp_workspace / 'vault' / 'crafts'}\n"
            "|cols: name\tdescription\tstatus\tuses\tlast-used\n"
            f"|saved-craft\tINDEX SHOULD STAY OUT OF CONTEXT\t{status}\t0\t\n"
        )
        if enabled is not None:
            write_config(csp_workspace, "config.yml", f"plugin:\n  craft_index:\n    enabled: {str(enabled).lower()}\n")
        calls = csp_workspace / "csp-calls.log"
        real_csp.unlink()
        real_csp.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{calls}"\nexec "{real_csp_source}" "$@"\n')
        real_csp.chmod(0o755)

        result = run_script("hooks/session_start.sh", stdin=json.dumps({"session_id": "indexoff"}), env=csp_env)

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert "INDEX SHOULD STAY OUT OF CONTEXT" not in payload["hookSpecificOutput"]["additionalContext"]
        assert "[CSP Saved & Imported Crafts]" not in payload["hookSpecificOutput"]["additionalContext"]
        assert "loaded in context" not in payload["systemMessage"]
        assert "craft index" not in calls.read_text()
        log_file = csp_workspace / "logs" / "session_start_err.log"
        assert not log_file.exists() or "csp craft index read failed" not in log_file.read_text()


class TestCraftHint:
    def test_included_when_enabled_and_plugin_root_set(self, real_csp, run_script, csp_env, csp_workspace, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("## Craft Hint\nRemember to capture this.")

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        ctx = payload["hookSpecificOutput"]["additionalContext"]
        assert "Remember to capture this." in ctx

    def test_omitted_when_disabled_via_config_yml(self, real_csp, run_script, csp_env, csp_workspace, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("## Craft Hint\nShould not appear.")
        write_config(csp_workspace, "config.yml", "plugin:\n  craft_hint:\n    enabled: false\n")

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        ctx = payload["hookSpecificOutput"]["additionalContext"]
        assert "Should not appear" not in ctx

    def test_additional_context_is_empty_when_nothing_to_report(self, real_csp, run_script, csp_env, csp_workspace):
        # `systemMessage` (setup status) is still emitted regardless.
        (csp_workspace / "vault").mkdir(parents=True)

        result = run_script("hooks/session_start.sh", stdin="{}", env=csp_env)

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert payload["hookSpecificOutput"]["additionalContext"] == ""
        assert "systemMessage" in payload

    def test_missing_prompt_file_is_tolerated_when_hint_enabled_and_plugin_root_set(
        self, real_csp, run_script, csp_env, csp_workspace, tmp_path
    ):
        plugin_root = tmp_path / "plugin"
        plugin_root.mkdir()  # no prompts/ dir at all
        (csp_workspace / "vault").mkdir(parents=True)

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert payload["hookSpecificOutput"]["additionalContext"] == ""

    def test_hint_alone_with_no_crafts(self, real_csp, run_script, csp_env, csp_workspace, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("ONLY THE HINT")
        (csp_workspace / "vault").mkdir(parents=True)  # no crafts_index.md

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert _without_intro(payload["hookSpecificOutput"]["additionalContext"]) == "ONLY THE HINT"

    @pytest.mark.parametrize(
        "config_yml_content",
        [
            pytest.param(None, id="no-config-yml-at-all"),
            pytest.param("csp: {}\n", id="config-yml-with-no-plugin-key"),
            pytest.param("plugin:\n  craft_hint: {}\n", id="craft-hint-key-with-no-enabled-subkey"),
            pytest.param("plugin:\n  craft_hint:\n    enabled: true\n", id="explicit-enabled-true"),
        ],
    )
    def test_hint_defaults_to_enabled_for_every_absent_or_true_shaped_config(
        self, real_csp, run_script, csp_env, csp_workspace, tmp_path, config_yml_content
    ):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("HINT")
        (csp_workspace / "vault").mkdir(parents=True)
        if config_yml_content is not None:
            write_config(csp_workspace, "config.yml", config_yml_content)

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert _without_intro(payload["hookSpecificOutput"]["additionalContext"]) == "HINT"

    def test_hint_disabled_only_by_an_explicit_false(self, real_csp, run_script, csp_env, csp_workspace, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        (plugin_root / "prompts" / "craft-hint.md").write_text("HINT")
        (csp_workspace / "vault").mkdir(parents=True)
        write_config(csp_workspace, "config.yml", "plugin:\n  craft_hint:\n    enabled: false\n")

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        payload = _json_payload(result.stdout)
        assert payload["hookSpecificOutput"]["additionalContext"] == ""


class TestSessionStartPrompt:
    @pytest.mark.parametrize("missing", [None, "csp-intro"])
    def test_plugin_root_prompt_loading(self, fake_cmd, run_script, tmp_path, missing):
        plugin = tmp_path / "plugin with spaces"
        prompts = plugin / "prompts"
        prompts.mkdir(parents=True)
        (prompts / "craft-hint.md").write_text("HINT CONTENT\n")
        marker = tmp_path / "expanded"
        intro = f'[CSP]\nKeep "$HOME", `literal`, {{{{tokens}}}} and $(touch "{marker}") unchanged.'
        if missing is None:
            (prompts / "csp-intro.md").write_text(intro + "\n")
        fake_cmd(
            "csp",
            {
                "--output json init plugin --check": {"stdout": '{"findings":[],"ready":true}\n'},
                "--output json config get": {"stdout": "{}\n"},
                "--version": {"stdout": "1.0.0\n"},
                "--channel": {"stdout": "release\n"},
            },
        )

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={"CSP_WORKSPACE": str(tmp_path / ".csp"), "CLAUDE_PLUGIN_ROOT": str(plugin)},
            cwd=tmp_path,
        )

        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        ctx = _json_payload(result.stdout)["hookSpecificOutput"]["additionalContext"]
        expected_intro = intro if missing is None else ""
        assert ctx == (expected_intro + "\n\n" if expected_intro else "") + "HINT CONTENT"
        assert not marker.exists()


class TestCraftConsumption:
    @pytest.mark.parametrize("cached", [None, "fresh", "stale", "malformed"])
    def test_startup_only_reads_local_setup_and_config(self, fake_cmd, run_script, tmp_path, cached):
        workspace = tmp_path / ".csp"
        cache = workspace / ".cache" / "sync_status.json"
        if cached:
            cache.parent.mkdir(parents=True)
            cache.write_text(
                "invalid json"
                if cached == "malformed"
                else json.dumps(
                    {
                        "ts": time.time() - (90_000 if cached == "stale" else 0),
                        "report": {"recalled": [{"name": "old-craft"}], "updates": [{"name": "old-update"}]},
                    }
                )
            )
        previous = cache.read_bytes() if cache.exists() else None
        plugin_root = tmp_path / "plugin"
        (plugin_root / "prompts").mkdir(parents=True)
        _copy_intro_templates(plugin_root)
        (plugin_root / "prompts" / "craft-hint.md").write_text("HINT CONTENT")
        call_log = tmp_path / "csp-calls.txt"
        csp = fake_cmd(
            "csp",
            {
                "--output json init plugin --check": {"stdout": '{"findings":[],"ready":true}\n'},
                "--output json config get": {"stdout": "{}\n"},
                "--version": {"stdout": "1.0.0\n"},
                "--channel": {"stdout": "release\n"},
            },
        )
        stub = csp.with_name("csp-stub")
        csp.rename(stub)
        csp.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{call_log}"\nexec "{stub}" "$@"\n')
        csp.chmod(0o755)

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={
                "CSP_WORKSPACE": str(workspace),
                "CLAUDE_PLUGIN_ROOT": str(plugin_root),
            },
        )

        assert result.returncode == 0
        ctx = _json_payload(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert ctx == _CSP_INTRO + "\n\nHINT CONTENT"
        calls = call_log.read_text().splitlines()
        assert sorted(calls) == sorted(
            [
                "--output json init plugin --check",
                "--output json config get",
                "--channel",
            ]
        )
        assert (cache.read_bytes() if cache.exists() else None) == previous


class TestFullContextOrdering:
    """When every contributor to `additionalContext` fires at once, the script
    assembles them in a specific order (the CSP orientation line first, then
    the craft hint instructions, then the discover hint, each separated by
    a blank line). This pins that composition so a future edit to any one
    section can't silently reorder or drop a separator on the others."""

    def test_intro_and_hints_combine_in_order(self, real_csp, run_script, csp_env, csp_workspace, tmp_path):
        plugin_root = tmp_path / "plugin"
        (plugin_root / ".claude-plugin").mkdir(parents=True)
        (plugin_root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "0.0.0-unused"}))
        (plugin_root / "prompts").mkdir(parents=True)
        _copy_intro_templates(plugin_root)
        (plugin_root / "prompts" / "discover-hint.md").write_text("DISCOVER HINT CONTENT")
        (plugin_root / "prompts" / "craft-hint.md").write_text("HINT CONTENT")

        result = run_script(
            "hooks/session_start.sh",
            stdin="{}",
            env={**csp_env, "CLAUDE_PLUGIN_ROOT": str(plugin_root)},
        )

        assert result.returncode == 0
        ctx = _json_payload(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert ctx == f"{_CSP_INTRO}\n\nHINT CONTENT\n\nDISCOVER HINT CONTENT"


class TestFailureLogging:
    """Every `csp` call this hook depends on is swallowed (`2>/dev/null ||
    fallback`) so a real failure is otherwise invisible. logs/session_start_err.log
    is the only place it surfaces -- mirrors the CLI's own always-on
    logs/csp_err.log (see cli.py _configure_logging)."""

    def test_no_log_written_when_everything_succeeds(self, real_csp, run_script, csp_env, csp_workspace):
        result = run_script(
            "hooks/session_start.sh", stdin="{}", env={**csp_env, "CSP_SESSION_START_SLOW_SECS": "3600"}
        )

        assert result.returncode == 0
        log_file = csp_workspace / "logs" / "session_start_err.log"
        assert not log_file.exists()
