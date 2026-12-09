"""The runner returns an operation's result. Agent workspaces live under the CSP workspace."""

from __future__ import annotations

import stat
from contextlib import nullcontext
from pathlib import Path

import pytest

from csp.providers.isolated_agent import runner
from csp.workflow import isolated_agent


def _workspace() -> object:
    return nullcontext(Path("/unused"))


def test_run_operation_returns_the_agent_result(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run_one(job: dict, timeout: int, agent_workspace: object) -> dict:
        seen.update(job=job, timeout=timeout, agent_workspace=agent_workspace)
        return {"exit": 0, "result": {"cleared": True}, "add_dirs": job["add_dirs"]}

    monkeypatch.setattr(runner, "run_one", fake_run_one)

    result = runner.run_operation("audit", add_dirs=["/craft"], prompt="craft_path: /craft", agent_workspace=_workspace)

    assert result == {"cleared": True}
    assert seen == {
        "job": {"agent": "audit", "add_dirs": ["/craft"], "prompt": "craft_path: /craft"},
        "timeout": runner.DEFAULT_TIMEOUT,
        "agent_workspace": _workspace,
    }


def test_run_operation_passes_tool_grants_to_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs: list[dict] = []
    monkeypatch.setattr(runner, "run_one", lambda job, timeout, agent_workspace: jobs.append(job) or {"exit": 0})

    runner.run_operation("clean", add_dirs=[], prompt="p", agent_workspace=_workspace, allowed_tools="Edit(/x/**)")

    assert jobs[0]["allowed_tools"] == "Edit(/x/**)"


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        ({"exit": 1, "error": "host not installed"}, "host not installed"),
        ({"exit": 1}, "isolated clean agent failed"),
    ],
)
def test_run_operation_raises_with_the_failure_detail(
    monkeypatch: pytest.MonkeyPatch, outcome: dict, message: str
) -> None:
    monkeypatch.setattr(runner, "run_one", lambda job, timeout, agent_workspace: outcome)

    with pytest.raises(runner.IsolatedAgentError, match=message):
        runner.run_operation("clean", add_dirs=[], prompt="p", agent_workspace=_workspace)


def test_run_isolated_runs_the_operation_in_the_given_csp_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    used: list[Path] = []

    def fake_run_one(job: dict, timeout: int, agent_workspace) -> dict:
        with agent_workspace() as directory:
            used.append(directory)
        return {"exit": 0, "result": "done"}

    monkeypatch.setattr(runner, "run_one", fake_run_one)

    assert isolated_agent.run_isolated("audit", add_dirs=[], prompt="p", workspace=tmp_path) == "done"
    assert used[0].is_relative_to(tmp_path.resolve() / ".scratch" / "agents")


def test_an_agent_workspace_is_a_private_directory_under_the_csp_workspace(tmp_path: Path) -> None:
    with isolated_agent.agent_workspace(tmp_path) as directory:
        assert directory.parent.parent == (tmp_path / ".scratch" / "agents").resolve()
        assert directory.name == "workspace"
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        (directory / "copy.txt").write_text("input")

    assert not list((tmp_path / ".scratch" / "agents").iterdir())


def test_an_agent_workspace_is_removed_when_the_run_fails(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="boom"), isolated_agent.agent_workspace(tmp_path) as directory:
        (directory / "copy.txt").write_text("input")
        raise RuntimeError("boom")

    assert not list((tmp_path / ".scratch" / "agents").iterdir())


def test_concurrent_agent_workspaces_do_not_collide(tmp_path: Path) -> None:
    with isolated_agent.agent_workspace(tmp_path) as first, isolated_agent.agent_workspace(tmp_path) as second:
        assert first != second
        assert first.is_dir() and second.is_dir()


def test_the_agent_workspace_follows_csp_workspace_when_none_is_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CSP_WORKSPACE", str(tmp_path))

    with isolated_agent.agent_workspace() as directory:
        assert directory.is_relative_to(tmp_path.resolve() / ".scratch" / "agents")
