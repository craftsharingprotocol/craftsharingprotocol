"""Configuration lives under vault/config. A workspace in the older layout is refused, not read."""

from __future__ import annotations

from pathlib import Path

import pytest

from csp.workflow.health import LAYOUT_ID, run_workspace_checks
from csp.workflow.init import run_workspace_init
from csp.workspace import Workspace

DIRECTORIES = [
    "vault/ranker-preferences",
    "vault/craft-state",
    "vault/declines",
    "analytics",
    "local/drafts",
    "fetched",
]
OLD = ["config.yml", "servers.yml", "auditors.yml", "vault/stores.yml", *DIRECTORIES]


def _files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


def test_a_fresh_workspace_keeps_its_configuration_in_vault_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / ".csp")

    assert run_workspace_init(ws).success

    config = ws.vault.config_dir
    assert config == ws.root / "vault" / "config"
    assert {path.name for path in config.iterdir()} == {"config.yml", "stores.yml", "auditors.yml"}
    assert ws.vault.data_dir == ws.root / "vault" / "data"
    assert ws.analytics_dir == ws.vault.data_dir / "analytics" and ws.analytics_dir.is_dir()
    for name in ("analytics", "local"):
        assert not (ws.root / name).exists()
    for name in ("config.yml", "servers.yml", "auditors.yml"):
        assert not (ws.root / name).exists()
    assert not (ws.vault.root / "stores.yml").exists()


@pytest.mark.parametrize("old", OLD)
def test_init_refuses_a_workspace_in_the_older_layout_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old: str
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / ".csp")
    path = ws.root / old
    path.parent.mkdir(parents=True)
    path.mkdir() if old in DIRECTORIES else path.write_text("old")

    result = run_workspace_init(ws)

    assert not result.success
    assert [step.step for step in result.steps] == ["workspace-layout"]
    assert "older workspace layout" in str(result.steps[0].error)
    assert old.rsplit("/", 1)[-1] in str(result.steps[0].error)
    assert _files(ws.root) == ([] if old in DIRECTORIES else [path])


@pytest.mark.parametrize("old", OLD)
def test_health_reports_the_older_layout(tmp_path: Path, old: str) -> None:
    ws = Workspace(root=tmp_path / ".csp")
    path = ws.root / old
    path.parent.mkdir(parents=True)
    path.mkdir() if old in DIRECTORIES else path.write_text("old")

    findings = [check for check in run_workspace_checks(ws) if check.id == LAYOUT_ID]

    assert len(findings) == 1
    assert findings[0].interactive and "csp init workspace" in findings[0].message


def test_a_workspace_in_the_new_layout_has_no_layout_finding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    ws = Workspace(root=tmp_path / ".csp")
    assert run_workspace_init(ws).success

    assert not [check for check in run_workspace_checks(ws) if check.id == LAYOUT_ID]
