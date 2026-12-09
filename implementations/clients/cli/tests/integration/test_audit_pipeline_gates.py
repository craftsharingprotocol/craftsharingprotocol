"""Audit gates run the configured pipeline through real auditor subprocesses."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from csp.cli import app
from csp.workflow.audit import require_cleared_audit
from csp.workspace import Workspace
from csp.workspace.providers.craft_submission_fs import read_revision
from tests.config_helpers import config_file, write_config
from tests.craft_helpers import CRAFT_ID, write_craft

pytestmark = pytest.mark.real_auditors

CLEAR = 'echo \'{"schema_version":1,"cleared":true,"findings":[],"message":""}\'\n'
BLOCK = (
    'path=$(sed -n \'s/.*"craft_path":"\\([^"]*\\)".*/\\1/p\')\n'
    'echo "{\\"schema_version\\":1,\\"cleared\\":true,\\"findings\\":[{\\"file\\":\\"CRAFT.md\\",'
    '\\"severity\\":\\"critical\\",\\"category\\":\\"policy\\",\\"description\\":\\"Read $path/CRAFT.md\\"}],'
    '\\"message\\":\\"Checked $path\\"}"\n'
)


def _workspace(tmp_path: Path, **scripts: str) -> Path:
    root = tmp_path / ".csp"
    root.mkdir()
    lines = ["schema_version: 1", "auditors:"]
    for name, body in scripts.items():
        write_config(root, f"{name}.sh", body)
        lines += [f"  {name}:", f"    command: [bash, {name}.sh]", "    version: '1'"]
    if scripts:
        write_config(root, "auditors.yml", "\n".join(lines) + "\n")
    return root


def _audit(root: Path, folder: Path):  # noqa: ANN202
    return CliRunner().invoke(app, ["--workspace", str(root), "--output", "json", "craft", "audit", str(folder)])


def _records(root: Path) -> list[Path]:
    return list((root / "vault" / "data" / "craft-state" / CRAFT_ID / "audits" / "publication").glob("*.audit.yaml"))


def test_every_auditor_runs_and_findings_name_their_auditor(tmp_path: Path) -> None:
    root = _workspace(tmp_path, company=BLOCK, owner=CLEAR)
    folder = tmp_path / "draft"
    write_craft(folder, name="demo")

    result = _audit(root, folder)

    assert result.exit_code == 1, result.output
    output = json.loads(result.stdout)
    assert output["cleared"] is False
    assert [item["auditor"] for item in output["auditors"]] == ["company", "owner"]
    assert [(item["auditor"], item["severity"]) for item in output["findings"]] == [("company", "critical")]
    assert output["findings"][0]["description"] == f"Read {folder}/CRAFT.md"
    assert output["message"] == f"company: Checked {folder}"
    assert len(_records(root)) == 1


def test_a_missing_registry_fails_closed(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    folder = tmp_path / "draft"
    write_craft(folder, name="demo")

    result = _audit(root, folder)

    assert result.exit_code == 1
    assert "auditor registry not found" in result.output and "csp init check" in result.output
    assert not _records(root)


def test_an_auditor_failure_records_nothing(tmp_path: Path) -> None:
    root = _workspace(tmp_path, broken="echo oops >&2\nexit 3\n", owner=CLEAR)
    folder = tmp_path / "draft"
    write_craft(folder, name="demo")

    result = _audit(root, folder)

    assert result.exit_code == 1
    assert "auditor 'broken' failed" in result.output and "oops" in result.output
    assert not _records(root)


def _registry_text(*names: str) -> str:
    lines = ["schema_version: 1", "auditors:"]
    for name in names:
        lines += [f"  {name}:", f"    command: [bash, {name}.sh]", "    version: '1'"]
    return "\n".join(lines) + "\n"


def _cleared_draft(tmp_path: Path, **scripts: str):  # noqa: ANN202
    root = _workspace(tmp_path, **scripts)
    folder = tmp_path / "draft"
    write_craft(folder, name="demo")
    assert _audit(root, folder).exit_code == 0
    return root, folder, Workspace(root=root), read_revision(folder)


def test_a_saved_assessment_survives_registry_changes(tmp_path: Path) -> None:
    root, folder, ws, revision = _cleared_draft(tmp_path, owner=CLEAR)
    write_config(root, "extra.sh", BLOCK)
    registry = config_file(root, "auditors.yml")

    registry.write_text(_registry_text("extra", "owner"))
    require_cleared_audit(ws, revision, folder)
    registry.write_text(registry.read_text().replace("version: '1'", "version: '2'"))
    require_cleared_audit(ws, revision, folder)
    registry.write_text(_registry_text("owner"))
    require_cleared_audit(ws, revision, folder)


def test_an_added_auditor_runs_on_the_next_explicit_audit(tmp_path: Path) -> None:
    root, folder, ws, revision = _cleared_draft(tmp_path, owner=CLEAR)
    write_config(root, "company.sh", BLOCK)
    write_config(root, "auditors.yml", _registry_text("company", "owner"))

    result = _audit(root, folder)

    assert result.exit_code == 1, result.output
    assert [item["auditor"] for item in json.loads(result.stdout)["auditors"]] == ["company", "owner"]
    assert len(_records(root)) == 1
    with pytest.raises(ValueError, match="Publishing refused"):
        require_cleared_audit(ws, revision, folder)


def test_a_blocking_assessment_stays_blocking_until_an_explicit_audit(tmp_path: Path) -> None:
    root = _workspace(tmp_path, company=BLOCK)
    folder = tmp_path / "draft"
    write_craft(folder, name="demo")
    assert _audit(root, folder).exit_code == 1
    ws, revision = Workspace(root=root), read_revision(folder)
    write_config(root, "owner.sh", CLEAR)
    write_config(root, "auditors.yml", _registry_text("owner"))

    with pytest.raises(ValueError, match="Publishing refused"):
        require_cleared_audit(ws, revision, folder)

    assert _audit(root, folder).exit_code == 0
    require_cleared_audit(ws, revision, folder)


def test_changed_content_needs_a_new_audit(tmp_path: Path) -> None:
    root, folder, ws, _ = _cleared_draft(tmp_path, owner=CLEAR)
    changed = write_craft(folder, name="demo", body="Different guidance.\n")

    with pytest.raises(ValueError, match="Audit required"):
        require_cleared_audit(ws, changed, folder)


@pytest.mark.parametrize("registry", [None, "", "auditors: {}\n", "auditors: ["])
def test_a_cached_assessment_still_requires_a_usable_registry(tmp_path: Path, registry: str | None) -> None:
    root, folder, ws, revision = _cleared_draft(tmp_path, owner=CLEAR)
    path = config_file(root, "auditors.yml")
    if registry is None:
        path.unlink()
    else:
        path.write_text(registry)

    with pytest.raises(ValueError, match="csp init check"):
        require_cleared_audit(ws, revision, folder)
