"""Fast, non-live coverage of the host-aware isolated-agent runner's Devin path.

Asserts `csp craft audit` works with `claude` off PATH (see
the isolated agent runner's `detect_host`/`_run_one_scratch`). That needs
*something* to stand in for a working agent, which a real Devin session
provides but costs quota and isn't available in CI.

Host detection's ancestry tier looks at the real process tree, not what's
merely on PATH (that's the whole point -- see the plan doc), so a stand-in
for "running under Devin" needs a real ancestor process whose executable is
literally named `devin` -- the `devin_ancestor` fixture in conftest.py,
shared with test_devin_live.py, which needs the same trick for the same
reason.

What none of this covers: whether a real Devin agent, given the actual
audit.md prompt, complies with --sandbox and produces a sensible verdict.
That needs a live session -- see test_devin_live.py and
`make test-hosts-live`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from csp.testing.auditors import seed_registry

from live_sessions import BENIGN_CRAFT_BODY, write_craft

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_ROOT = REPO_ROOT / "implementations/plugins/csp"

_FAKE_DEVIN_STUB = """#!/usr/bin/env python3
# Stands in for a real Devin agent for a fast, non-live test. Devin's own
# prompt is the last argv element; find "craft_path: <path>" in it (the runner
# has already rewritten it to a scratch path before this process ever sees it)
# and behave the way a compliant audit agent would: report its verdict as bare
# JSON on stdout, writing no files.
import re
import sys

argv_joined = " ".join(sys.argv[1:])
if not re.search(r"craft_path:\\s*(\\S+)", argv_joined):
    print("fake devin: no craft_path found in prompt", file=sys.stderr)
    sys.exit(1)
print('{"cleared": true, "findings": [], "message": ""}')
"""

_SLOW_FAKE_DEVIN_STUB = """#!/usr/bin/env python3
# Stands in for a hung/slow real session. Sleeps well past any short
# --timeout a test gives the isolated agent runner, so it deterministically
# and cheaply exercises the subprocess.TimeoutExpired path.
import time

time.sleep(5)
print('{"cleared": true}')
"""


def test_audit_dispatches_to_devin_when_claude_is_absent(tmp_path: Path, devin_ancestor: Path) -> None:
    """Run `csp craft audit` as a child of a real process named `devin`, with
    `claude` off PATH and `AI_AGENT` unset: host detection's ancestry tier
    finds `devin`, and the run completes through that branch -- scratch-copy,
    rewrite, invoke, copy back, cross-check the sidecar. The specific
    regression this guards: `claude CLI not found in PATH` used to be an
    unconditional failure with no alternative, regardless of what else was
    running or installed.
    """
    csp = shutil.which("csp")
    uv = shutil.which("uv")
    if not csp or not uv:
        pytest.skip("needs csp and uv on PATH")

    craft_dir = tmp_path / "crafts" / "hello-world-craft"
    write_craft(craft_dir, "hello-world-craft", BENIGN_CRAFT_BODY)

    # The dispatched-to `devin` (the python stub) goes on PATH, where
    # _run_one_scratch's own `subprocess.run(["devin", ...])` will find it.
    # devin_ancestor is a distinct binary, invoked by absolute path (not via
    # PATH), so it can't collide with the stub.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").symlink_to(uv)
    fake_devin_stub = bin_dir / "devin"
    fake_devin_stub.write_text(_FAKE_DEVIN_STUB)
    fake_devin_stub.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k != "AI_AGENT"}
    env["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    env["CLAUDE_PLUGIN_ROOT"] = str(PLUGIN_ROOT)
    env["CSP_WORKSPACE"] = str(tmp_path / "csp")
    seed_registry(tmp_path / "csp")

    proc = subprocess.run(  # noqa: S603
        [str(devin_ancestor), csp, "--output", "json", "craft", "audit", str(craft_dir)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    combined = (proc.stdout + proc.stderr).strip()
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        result = {}

    assert result.get("success") is True, f"expected the Devin branch to complete the audit:\n{combined[:800]}"
    assert result.get("cleared") is True


def test_devin_timeout_returns_a_clear_error(tmp_path: Path, devin_ancestor: Path) -> None:
    """_run_one_scratch's exit:124 timeout path has never been exercised.
    Waiting out a real slow/hanging session would cost wall-clock time
    and quota for no extra signal -- a stub that sleeps past a short
    --timeout is cheap and deterministic instead.
    """
    craft_dir = tmp_path / "crafts" / "hello-world-craft"
    write_craft(craft_dir, "hello-world-craft", BENIGN_CRAFT_BODY)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_devin_stub = bin_dir / "devin"
    fake_devin_stub.write_text(_SLOW_FAKE_DEVIN_STUB)
    fake_devin_stub.chmod(0o755)

    env = {k: v for k, v in os.environ.items() if k != "AI_AGENT"}
    env["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    env["CSP_WORKSPACE"] = str(tmp_path / "csp")
    seed_registry(tmp_path / "csp")

    manifest = json.dumps({"agent": "audit", "add_dirs": [str(craft_dir)], "prompt": f"craft_path: {craft_dir}"})

    proc = subprocess.run(  # noqa: S603
        [str(devin_ancestor), sys.executable, "-m", "csp.workflow.isolated_agent", "--timeout=1"],
        input=manifest + "\n",
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )

    job_result = None
    for line in proc.stdout.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("job") == 0:
            job_result = obj
            break

    assert job_result is not None, f"expected a job-0 result line:\n{proc.stdout[:2000]}\n{proc.stderr[:1000]}"
    assert job_result.get("exit") == 124, f"expected a timeout exit code:\n{job_result}"
    assert job_result.get("error") == "timeout"
