"""Pytest fixtures for CSP CLI tests."""

from __future__ import annotations

import os
import sys

# csp.commands.output resolves CSP_OUTPUT into NO_COLOR / Typer's rich_markup_mode
# once, as a side effect of its first import — before any test module's `from
# csp.cli import app` runs. Must be set here (module-level, before that import can
# happen anywhere in the session), not in a fixture: a fixture only runs per-test,
# long after the one-time resolution already happened. Without this, CliRunner
# output carries Rich styling that can split an option name like `--host` across
# adjacent ANSI spans (`-\x1b[0m-host`), making plain `in result.output` substring
# assertions on help/usage/error text flaky depending on Rich's span-merging.
# setdefault so an explicitly-set CSP_OUTPUT (e.g. to inspect real rich output) wins.
os.environ.setdefault("CSP_OUTPUT", "plain")

from pathlib import Path
from typing import Generator

import pytest

from csp.testing.auditors import use_in_process_auditors
from csp.workspace import Workspace

_GIT_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_EXEC_PATH",
)


@pytest.fixture(autouse=True)
def _clear_git_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    """Unset git environment variables inherited from pre-commit hooks.

    Without this, git subprocesses in tests use GIT_DIR set by the hook and
    commit to the host repo instead of the test's temp directory.
    """
    for var in _GIT_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    git_config = tmp_path_factory.mktemp("git_config") / "config"
    git_config.write_text(
        "[user]\nname = CSP Test\nemail = csp@example.test\n[commit]\ngpgsign = false\n[core]\nhooksPath = /dev/null\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("CSP_TELEMETRY", "0")
    monkeypatch.delenv("CSP_TELEMETRY_ENVIRONMENT", raising=False)
    yield


@pytest.fixture(autouse=True)
def _isolate_local_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Keep workspace defaults and agent settings inside each test's directory."""
    root = tmp_path / "csp-workspace"
    monkeypatch.setenv("CSP_WORKSPACE", str(root))
    if cli_module := sys.modules.get("csp.cli"):
        monkeypatch.setattr(cli_module, "WORKSPACE", root)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    monkeypatch.delenv("CSP_PLUGIN_DIR", raising=False)
    yield


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_auditors: use the workspace's auditors.yml and subprocess runner")


@pytest.fixture(autouse=True)
def _in_process_auditors(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit through the in-process security auditor unless a test needs the real registry and runner."""
    if request.node.get_closest_marker("real_auditors") is None:
        use_in_process_auditors(monkeypatch)


@pytest.fixture
def tmp_csp_home(tmp_path: Path) -> Path:
    """Create a minimal ~/.csp/ directory tree in a temp path."""
    csp = tmp_path / ".csp"
    (csp / "vault").mkdir(parents=True)
    (csp / "vault" / "data" / "analytics").mkdir(parents=True)
    (csp / "csp-published" / "crafts").mkdir(parents=True)
    (csp / "vault" / "sessions").mkdir(parents=True)
    (csp / ".version").write_text("0.6.4")
    (csp / ".workspace-version").write_text("1\n")
    return csp


@pytest.fixture
def tmp_paths(tmp_csp_home: Path) -> Workspace:
    """Workspace backed by the temp directory tree."""
    return Workspace(root=tmp_csp_home)


@pytest.fixture
def sample_craft_yml() -> str:
    return """\
name: retry-with-backoff
type: pattern
version: 1.0.0
domains: [backend, reliability]
lineage:
  - action: forged
    by: github.com/alice
    at: "2026-01-01"
"""


@pytest.fixture
def sample_imported_craft_yml() -> str:
    return """\
name: circuit-breaker
type: pattern
version: 2.1.0
domains: [backend, reliability]
lineage:
  - action: forged
    by: github.com/alice
    at: "2026-01-01"
  - action: imported
    by: github.com/bob
    at: "2026-01-15"
    from:
      - csp+https://github.com/alice/csp-published#circuit-breaker@abc1234def56789
    stages:
      - type: audit
        by: github.com/bob
        output: {cleared: true, findings: [], message: ""}
"""


@pytest.fixture
def sample_usage_jsonl() -> str:
    return (Path(__file__).parent / "fixtures" / "sessions" / "csp.craft.loaded.jsonl").read_text()
