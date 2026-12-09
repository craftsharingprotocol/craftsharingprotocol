"""Codex dispatch through the real manifest runner, with a scripted host in non-live tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from csp.testing.auditors import seed_registry

_CODEX = r"""
import json, os, pathlib, re, sys, time

args = sys.argv[1:]
time.sleep(float(os.environ.get("CSP_CODEX_STUB_SLEEP", "0")))
home = pathlib.Path(os.environ["CODEX_HOME"])
json.dump({"argv": args, "cwd": os.getcwd(), "home": str(home),
           "config_copied": (home / "config.toml").exists(),
           "auth_mode": (home / "auth.json").stat().st_mode & 0o777,
           "claude_leaked": "CLAUDECODE" in os.environ}, open(os.environ["CSP_CODEX_CAPTURE"], "w"))
prompt = args[-1]
craft = pathlib.Path(re.search(r"craft_path:\s*(\S+)", prompt)[1])
output = pathlib.Path(re.search(r"output_path:\s*(\S+)", prompt)[1])
(craft / "input.txt").write_text("modified by child")
if os.environ.get("CSP_CODEX_STUB_SYMLINK"):
    output.symlink_to(craft / "input.txt")
else:
    output.write_text("cleared: true\n")
print(json.dumps({"cleared": True, "craft_path": str(craft)}))
sys.exit(int(os.environ.get("CSP_CODEX_STUB_EXIT", "0")))
"""


@pytest.fixture
def codex_job(tmp_path: Path, bin_dir: Path) -> tuple[dict, dict[str, str], Path]:
    binary = bin_dir / "codex"
    binary.write_text(f"#!{sys.executable}\n{_CODEX}")
    binary.chmod(0o755)
    craft = tmp_path / "craft"
    craft.mkdir()
    (craft / "input.txt").write_text("original")
    output = tmp_path / "verdict.yml"
    home = tmp_path / "real-codex"
    home.mkdir()
    (home / "auth.json").write_text('{"fixture": true}')
    (home / "config.toml").write_text('model = "unrelated"')
    job = {
        "agent": "audit",
        "add_dirs": [str(craft)],
        "prompt": f"craft_path: {craft}\noutput_path: {output}",
        "allowed_tools": f"Edit(/{output})",
    }
    env = {
        "CSP_AGENT_HOST": "codex",
        "CODEX_HOME": str(home),
        "CLAUDECODE": "outer",
        "CSP_WORKSPACE": str(tmp_path / "workspace"),
        "CSP_CODEX_CAPTURE": str(tmp_path / "capture.json"),
    }
    return job, env, output


def job_result(stdout: str) -> dict:
    return next(item for line in stdout.splitlines() if (item := json.loads(line)).get("job") == 0)


def test_codex_audit_returns_only_granted_output(run_isolated_agent, codex_job) -> None:
    job, env, output = codex_job
    done = run_isolated_agent(stdin=json.dumps(job), env=env)
    assert done.returncode == 0, done.stderr
    assert job_result(done.stdout)["result"] == {"cleared": True, "craft_path": job["add_dirs"][0]}
    assert output.read_text() == "cleared: true\n"
    assert (Path(job["add_dirs"][0]) / "input.txt").read_text() == "original"
    seen = json.loads(Path(env["CSP_CODEX_CAPTURE"]).read_text())
    assert Path(seen["home"]).is_relative_to(Path(env["CSP_WORKSPACE"]))
    assert seen["auth_mode"] == 0o600
    assert not seen["config_copied"] and not seen["claude_leaked"]
    assert "features.shell_tool=false" in seen["argv"]
    assert "--model" not in seen["argv"]
    assert "--ignore-user-config" in seen["argv"]
    assert "--dangerously-bypass-approvals-and-sandbox" not in seen["argv"]
    assert not Path(seen["cwd"]).exists()


def test_codex_output_cannot_be_a_symlink(run_isolated_agent, codex_job) -> None:
    job, env, output = codex_job
    done = run_isolated_agent(stdin=json.dumps(job), env={**env, "CSP_CODEX_STUB_SYMLINK": "1"})
    assert done.returncode != 0
    assert "output escapes" in job_result(done.stdout)["error"]
    assert not output.exists()


def test_codex_input_symlinks_fail_before_launch(run_isolated_agent, codex_job) -> None:
    job, env, output = codex_job
    craft = Path(job["add_dirs"][0])
    (craft / "link").symlink_to(craft / "input.txt")
    done = run_isolated_agent(stdin=json.dumps(job), env=env)
    assert done.returncode != 0
    assert "inputs must not contain symlinks" in job_result(done.stdout)["error"]
    assert not output.exists()
    assert not Path(env["CSP_CODEX_CAPTURE"]).exists()


def test_codex_nonzero_exit_is_an_error(run_isolated_agent, codex_job) -> None:
    job, env, _ = codex_job
    done = run_isolated_agent(stdin=json.dumps(job), env={**env, "CSP_CODEX_STUB_EXIT": "7"})
    assert done.returncode != 0
    assert job_result(done.stdout)["exit"] == 7


def test_codex_timeout_is_an_error(run_isolated_agent, codex_job) -> None:
    job, env, _ = codex_job
    done = run_isolated_agent("--timeout=1", stdin=json.dumps(job), env={**env, "CSP_CODEX_STUB_SLEEP": "5"})
    assert done.returncode != 0
    assert job_result(done.stdout)["exit"] == 124


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("CSP_AGENT_HOST") != "codex", reason="select CSP_AGENT_HOST=codex explicitly")
def test_real_codex_audits_a_craft(tmp_path: Path) -> None:
    """The selected real host writes a verdict through the CLI's audit boundary."""
    from live_sessions import BENIGN_CRAFT_BODY, PLUGIN_ROOT, write_craft

    if not shutil.which("codex"):
        pytest.fail("CSP_AGENT_HOST=codex requires the codex CLI and a login")
    craft = tmp_path / "craft"
    write_craft(craft, "hello-world-craft", BENIGN_CRAFT_BODY)
    seed_registry(tmp_path / "workspace")
    done = subprocess.run(
        [str(Path(sys.executable).parent / "csp"), "--output", "json", "craft", "audit", str(craft)],
        env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), "CSP_WORKSPACE": str(tmp_path / "workspace")},
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert result["success"] and result["cleared"], result


def test_codex_scoped_directory_write_is_copied_back(run_isolated_agent, codex_job) -> None:
    job, env, _ = codex_job
    craft = Path(job["add_dirs"][0])
    job["allowed_tools"] += f",Edit(/{craft}/**)"
    done = run_isolated_agent(stdin=json.dumps(job), env=env)
    assert done.returncode == 0, done.stdout
    assert (craft / "input.txt").read_text() == "modified by child"
