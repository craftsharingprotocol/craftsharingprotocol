"""Shared fixtures for testing implementations/plugins/csp/hooks and implementations/plugins/csp/scripts.

These scripts are exercised as real subprocesses (bash/python), not imported,
since most of their logic is shell orchestration around the `csp` CLI.

Two ways to stand in for the `csp` CLI are available, deliberately kept
distinct:

- `real_csp` puts the *actual* CLI on PATH, built from the sibling implementations/clients/cli/
  checkout via the `csp` path-dependency in pyproject.toml (see [tool.uv.sources]).
  Prefer this whenever a test's job is to check that a script's assumptions
  about `csp`'s output (field names, `--output json` shape, exit codes) still
  hold -- a hand-written stub only encodes what *we* believe the CLI does
  today, so it can't catch the CLI and the script drifting apart. Combine
  with `csp_workspace`/`ws` to set up real on-disk state through the CLI's own
  models instead of hand-authoring YAML.
- `fake_cmd` stubs a command (csp, gh, claude, ...) with canned argv->output
  responses. Reach for this only for paths `real_csp` can't reach: simulating
  errors/missing-binary/network-down, or external tools (gh, claude) whose
  real invocation would need live network/auth.

The ambient PATH is filtered so that no directory on it holds a `csp`
executable (see `_filtered_system_path`). A globally `uv tool install`ed copy
or the installed plugin's own cache bin would otherwise leak into tests as a
silently stale stand-in for the CLI. `uv` itself (normally found in
`~/.local/bin`, one of the dropped dirs) is re-added explicitly.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from shutil import which
from typing import Any

import pytest
from csp.testing.auditors import use_in_process_auditors
from csp.workspace import Workspace

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_ROOT = REPO_ROOT / "implementations/plugins/csp"

_UV_TOOL_SHIM_DIR = str(Path.home() / ".local" / "bin")
_TEST_VENV_BIN_DIR = str(Path(sys.prefix) / "bin")
_CSP_CLI_VENV_BIN_DIR = str(REPO_ROOT / "implementations/clients/cli" / ".venv" / "bin")
_ACTIVE_VENV_BIN_DIR = str(Path(os.environ["VIRTUAL_ENV"]) / "bin") if os.environ.get("VIRTUAL_ENV") else None
_UV_REAL = which("uv")

# What the CLI and the isolated-agent runner read to name or choose the agent host.
_AGENT_HOST_ENV = frozenset({"AI_AGENT", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CSP_AGENT_HOST"})


@pytest.fixture(autouse=True)
def _disable_telemetry_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CSP_TELEMETRY", "0")


@pytest.fixture(autouse=True)
def _in_process_auditors(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """In-process CLI calls audit without a subprocess, so a test can fake the agent. Live tests stay real."""
    if not request.node.get_closest_marker("live"):
        use_in_process_auditors(monkeypatch)


@pytest.fixture(autouse=True)
def _no_inherited_agent_host(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """A test names the agent host it wants. It never inherits the one running pytest.

    Live tests start real sessions and build their own environments.
    """
    if request.node.get_closest_marker("live"):
        return
    for key in _AGENT_HOST_ENV:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _no_inherited_plugin_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test names the plugin dir it wants. It never inherits the one csp_scratch.sh exports."""
    monkeypatch.delenv("CSP_PLUGIN_DIR", raising=False)


_STUB_RUNNER = """#!/usr/bin/env python3
import json, os, sys

with open({responses_path!r}, encoding="utf-8") as f:
    responses = json.load(f)

argv = sys.argv[1:]
key = " ".join(argv)

match = None
for pattern in sorted((p for p in responses if p != "default"), key=len, reverse=True):
    if key == pattern or key.startswith(pattern + " "):
        match = responses[pattern]
        break
if match is None:
    match = responses.get("default", {{"exit": 1}})

for target, content in match.get("write", {{}}).items():
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as out:
        out.write(content)

sys.stdout.write(match.get("stdout", ""))
sys.stderr.write(match.get("stderr", ""))
sys.exit(match.get("exit", 0))
"""


def json_payload(stdout: str) -> dict:
    """Parse the `jq -n` JSON hook-output block out of a script's stdout.

    session_start.sh's status line is folded into this JSON's
    `systemMessage` field rather than echoed separately, so on the success
    path stdout is just this block. `.index("{")` still guards against any
    incidental leading output.
    """
    return json.loads(stdout[stdout.index("{") :])


def _make_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _filtered_system_path() -> str:
    """Ambient PATH with every directory that could shadow `real_csp` dropped.

    The rule is the invariant the fixture actually needs: no surviving
    directory holds a `csp` executable. That catches a globally `uv tool
    install`ed copy, the installed plugin's own versioned cache bin
    (`~/.claude/plugins/cache/<marketplace>/csp/<version>/bin`, a path that
    changes on every release and exists once per marketplace), and any other
    install location, without this list needing to learn each one.

    A fixed set of venv and shim dirs is dropped on top, whether or not a
    `csp` sits in them right now: this project's `.venv/bin` (`uv run pytest`
    prepends it), the sibling `implementations/clients/cli/.venv/bin`, `~/.local/bin`, and
    `$VIRTUAL_ENV/bin` for whatever venv the invoking shell has active. Those
    are the dirs a `uv sync` can populate mid-session, so the filtered PATH
    keeps the same shape either way.

    Without this, tests that don't request `real_csp` would still see a real
    CLI and couldn't exercise "csp missing". `uv` itself (normally found in
    `~/.local/bin`) is re-added explicitly by the `bin_dir` fixture.
    """
    dropped = {_UV_TOOL_SHIM_DIR, _TEST_VENV_BIN_DIR, _CSP_CLI_VENV_BIN_DIR}
    if _ACTIVE_VENV_BIN_DIR:
        dropped.add(_ACTIVE_VENV_BIN_DIR)
    dirs = [
        d for d in os.environ.get("PATH", "").split(os.pathsep) if d and d not in dropped and not which("csp", path=d)
    ]
    return os.pathsep.join(dirs)


@pytest.fixture
def plugin_root() -> Path:
    """The real implementations/plugins/csp/ directory, for tests asserting against
    on-disk paths under it (e.g. scripts/ referenced in error messages)."""
    return PLUGIN_ROOT


_DEVIN_ANCESTOR_C_SOURCE = """
#include <unistd.h>
#include <sys/wait.h>
int main(int argc, char **argv) {
    pid_t pid = fork();
    if (pid == 0) {
        execvp(argv[1], &argv[1]);
        _exit(127);
    }
    int status;
    waitpid(pid, &status, 0);
    return WEXITSTATUS(status);
}
"""


@pytest.fixture
def devin_ancestor(tmp_path: Path) -> Path:
    """A real process, literally named `devin`, to run a command as a child of.

    Host detection's ancestry tier looks at the real process tree, not what's
    merely on PATH -- a stand-in for "running under Devin" needs a real
    ancestor process whose executable is named `devin`. A shell script named
    `devin` doesn't do this: `ps -o comm=` reports the *interpreter* for a
    shebang script, not the script's own name. A compiled fork+wait binary
    does: it's a real process image, and staying alive (rather than
    exec-replacing itself) keeps its own name visible in the descendant's
    ancestry for as long as the child runs.

    Usage: `subprocess.run([str(devin_ancestor), real_argv[0], *real_argv[1:]], ...)`.
    Skips if no C compiler is available.
    """
    compiler = which("cc") or which("gcc") or which("clang")
    if not compiler:
        pytest.skip("needs a C compiler (cc/gcc/clang) on PATH to build the devin-ancestor stand-in")
    src = tmp_path / "devin-ancestor.c"
    src.write_text(_DEVIN_ANCESTOR_C_SOURCE)
    binary = tmp_path / "devin"
    subprocess.run(  # noqa: S603
        [compiler, "-O2", "-o", str(binary), str(src)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    probe = subprocess.run(  # noqa: S603
        [str(binary), "sh", "-c", 'ps -o comm= -p "$PPID"'],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
    )
    if os.path.basename(probe.stdout.strip()) != "devin":
        pytest.skip(
            "this environment cannot read a parent process's name with `ps` (a sandbox blocks it), "
            "so a fake Devin ancestor cannot be found; run these tests outside the sandbox"
        )
    return binary


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    """A directory prepended to PATH for scripts run via `run_script`/`fake_cmd`."""
    d = tmp_path / "bin"
    d.mkdir()
    if _UV_REAL:
        (d / "uv").symlink_to(_UV_REAL)
    return d


@pytest.fixture
def fake_cmd(bin_dir: Path):
    """Factory fixture: stub an external command by argv-prefix match.

    fake_cmd("csp", {
        "--output json store list": {"stdout": "{}\\n"},
        "config get plugin.craft_hint.enabled": {"stdout": "True\\n"},
        "default": {"exit": 1, "stderr": "no stub\\n"},
    })

    Matching picks the longest registered prefix of the invoked argv (joined by
    spaces) so that e.g. "config get" doesn't shadow "config get plugin.x".
    Missing keys fall back to "default" (exit 1 if that's absent too). A
    response may also include "write": {"/abs/path": "content"} to simulate
    side effects (e.g. a command that writes a cache file).
    """

    def _make(name: str, responses: dict[str, dict[str, Any]]) -> Path:
        responses_path = bin_dir / f".{name}-responses.json"
        responses_path.write_text(json.dumps(responses), encoding="utf-8")
        script = _STUB_RUNNER.format(responses_path=str(responses_path))
        target = bin_dir / name
        _make_executable(target, script)
        return target

    return _make


@pytest.fixture
def real_csp_source() -> Path:
    """Path to the real, locally-built csp console script, unsymlinked.

    Most tests want `real_csp` (puts it on PATH via `bin_dir`); use this one
    directly when building a fully custom, isolated PATH (see `isolated_path`).
    """
    venv_csp = Path(sys.prefix) / "bin" / "csp"
    assert venv_csp.exists(), (
        f"csp console script not found at {venv_csp} -- run `uv sync` in implementations/plugins/tests"
    )
    return venv_csp


@pytest.fixture
def real_csp(bin_dir: Path, real_csp_source: Path) -> Path:
    """Put the real, locally-built csp CLI on PATH (see module docstring)."""
    target = bin_dir / "csp"
    if target.exists() or target.is_symlink():
        target.unlink()
    target.symlink_to(real_csp_source)
    return target


@pytest.fixture
def real_csp_version(real_csp: Path) -> str:
    """Installed CLI package version."""
    result = subprocess.run([str(real_csp), "--version"], capture_output=True, text=True, check=True)  # noqa: S603
    return result.stdout.strip()


@pytest.fixture
def run_isolated_agent(bin_dir: Path):
    """Factory fixture: run the packaged isolated agent runner's manifest interface as a subprocess.

    run_isolated_agent("--timeout=1", stdin=json.dumps(job), env={"CSP_WORKSPACE": str(tmp_path)})
    """

    def _run(
        *args: str,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 30,
    ) -> subprocess.CompletedProcess[str]:
        full_env = dict(os.environ)
        full_env["PATH"] = f"{bin_dir}{os.pathsep}{_filtered_system_path()}"
        if env:
            full_env.update(env)
        return subprocess.run(  # noqa: S603
            [sys.executable, "-m", "csp.workflow.isolated_agent", *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(cwd) if cwd else None,
            timeout=timeout,
        )

    return _run


@pytest.fixture
def run_script(bin_dir: Path):
    """Factory fixture: run a script under implementations/plugins/csp/ as a subprocess.

    run_script("hooks/session_start.sh", stdin="{}", env={"CSP_WORKSPACE": str(tmp_path)})
    """

    def _run(
        rel_path: str,
        *args: str,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 30,
    ) -> subprocess.CompletedProcess[str]:
        script_path = PLUGIN_ROOT / rel_path
        assert script_path.exists(), f"missing script: {script_path}"

        full_env = dict(os.environ)
        # The Stop hooks branch on these; the shell that launched pytest must not change results.
        for name in ("CLAUDE_CODE_SESSION_ATTENDED", "CSP_STOP_HOOKS_HEADLESS"):
            full_env.pop(name, None)
        full_env["PATH"] = f"{bin_dir}{os.pathsep}{_filtered_system_path()}"
        if env:
            full_env.update(env)

        # .py scripts under implementations/plugins/csp/scripts/ carry PEP 723 inline
        # metadata and a `uv run --script` shebang; they are not marked
        # executable, so invoke uv explicitly rather than exec'ing the file.
        # Anything else (bin/csp, hooks/*.sh) is exec'd on its own shebang.
        interpreters = {".sh": ["bash"], ".py": ["uv", "run", "--script"]}
        interpreter = interpreters.get(script_path.suffix, [])
        return subprocess.run(  # noqa: S603
            [*interpreter, str(script_path), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=full_env,
            cwd=str(cwd) if cwd else None,
            timeout=timeout,
        )

    return _run


_SHELL_BASELINE_TOOLS = (
    "bash",
    "cat",
    "tr",
    "mkdir",
    "rm",
    "find",
    "stat",
    "date",
    "timeout",
    "ln",
    "sort",
    "cut",
    "head",
    "mktemp",
    "sed",
)


@pytest.fixture
def isolated_path(tmp_path: Path):
    """Factory: build a PATH containing *exactly* the named tools (plus a
    baseline of coreutils session_start.sh always needs) and nothing else.

    Plain directory-based PATH filtering (see `_filtered_system_path`) can't
    reliably simulate "jq is missing" -- macOS ships jq at both /usr/bin and
    (via Homebrew) /opt/homebrew/bin, and both directories carry other tools
    the script needs, so no single directory exclusion removes every jq
    while keeping everything else. This resolves each requested tool with
    `shutil.which` and symlinks it into a fresh, otherwise-empty directory,
    guaranteeing `command -v <omitted tool>` is genuinely false, not just
    "not found in the one place we thought to check".

    isolated_path()                    -> baseline tools, no jq, no csp
    isolated_path("jq")                -> baseline + jq, no csp
    isolated_path(csp=real_csp)        -> baseline + csp (via `real_csp`), no jq
    """

    def _build(*extra_tools: str, csp: Path | None = None) -> str:
        d = tmp_path / f"isolated-bin-{sum(1 for _ in tmp_path.glob('isolated-bin-*'))}"
        d.mkdir()
        for name in {*_SHELL_BASELINE_TOOLS, *extra_tools}:
            real = which(name)
            if real:
                (d / name).symlink_to(real)
        if csp is not None:
            (d / "csp").symlink_to(csp)
        return str(d)

    return _build


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect $HOME (and therefore ~/.csp, ~/.claude) into a temp directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def csp_workspace(tmp_path: Path) -> Path:
    """Root of a real, on-disk CSP workspace (a fresh ~/.csp equivalent).

    Pair with `real_csp` and set env={"CSP_WORKSPACE": str(csp_workspace)} in
    `run_script` calls so the script and any Python-side setup (via `ws`)
    agree on the same on-disk state.
    """
    root = tmp_path / ".csp"
    root.mkdir()
    return root


@pytest.fixture
def ws(csp_workspace: Path) -> Workspace:
    """Build fixture state through the same Workspace models as the CLI."""
    return Workspace(root=csp_workspace)


@pytest.fixture
def initialized_workspace(csp_workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    from csp.workflow.init import run_workspace_init

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    workspace = Workspace(root=csp_workspace)
    result = run_workspace_init(workspace)
    assert result.success, result
    return workspace


@pytest.fixture
def csp_env(csp_workspace: Path) -> dict[str, str]:
    """Baseline env for hermetically running the real csp CLI: an isolated
    workspace plus a fixed identity, so `csp config get`/`whoami` don't try
    to resolve the current user via a live `gh api user` network call."""
    return {"CSP_WORKSPACE": str(csp_workspace), "CSP_USER_URI": "github.com/test-user"}


@pytest.fixture
def write_real_craft(csp_workspace: Path):
    """Write a local working folder using SDK revision validation."""

    def _write(name: str = "sample-craft") -> Path:
        from csp_sdk.model import File, RevisionFiles
        from csp_sdk.model.identity import new_craft_id
        from csp_sdk.model.revision import complete_authored_revision

        craft_dir = csp_workspace / "vault" / "crafts" / name
        craft_dir.mkdir(parents=True, exist_ok=True)
        raw = (
            f"---\nname: {name}\ndescription: A test craft.\nkinds: [procedure]\n"
            "applicability_contexts: [Testing a workflow.]\n---\nUse the tested workflow.\n"
        )
        revision = complete_authored_revision(
            RevisionFiles((File("CRAFT.md", raw.encode()),)),
            identity=new_craft_id(),
            by="github.com/test-user",
            at="2026-01-01T00:00:00.000Z",
            environment={"csp.client.name": "cli", "csp.client.version": "0.14.0"},
        )
        for file in revision.files.files:
            (craft_dir / file.path).write_bytes(file.content)
        return craft_dir

    return _write


@pytest.fixture
def make_store(ws: Workspace):
    """Register a store."""

    def _make(slug: str = "alice/csp-store") -> None:
        from csp.formats.store import StoreRegistration
        from csp.store_uri import parse_store_input

        with ws.mutate_stores() as provider:
            provider.upsert(StoreRegistration(parse_store_input(slug)))

    return _make


def write_config(root: Path, name: str, text: str) -> Path:
    """Write ``<root>/vault/config/<name>``, creating its directory."""
    path = root / "vault" / "config" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
