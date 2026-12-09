"""Portable packages load without access to sibling repository components."""

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("build_plugin_package", ROOT / "scripts/build_plugin_package.py")
assert SPEC and SPEC.loader
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
SCHEMA = json.loads((Path(__file__).parent / "fixtures/agent-plugins/plugin.schema.json").read_text())


@pytest.fixture
def source(tmp_path: Path) -> Path:
    package = tmp_path / "implementations/plugins/csp"
    (package / ".claude-plugin").mkdir(parents=True)
    (package / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "csp", "version": "0.14.0", "repository": "https://github.com/example/csp", "agents": []})
    )
    skill = package / "skills/connect/backends.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "[Registration][servers]\n\n[servers]: ../../references/workspace/servers.yml.md#servers\n"
        "\n`[Example](../../references/commands/index.md)`\n"
    )
    docs = tmp_path / "implementations/clients/cli/docs"
    (docs / "commands").mkdir(parents=True)
    (docs / "commands/index.md").write_text("# Commands\n\n[Craft](craft.md)\n")
    (docs / "commands/craft.md").write_text(
        "# Craft\n\n[Spec](../../../../../specification/spec/data-model.md#craft)\n"
        "[Workspace](../workspace/servers.yml.md#servers)\n"
    )
    (docs / "workspace").mkdir(parents=True)
    (docs / "workspace/servers.yml.md").write_text("# Servers\n\n[Command](../commands/craft.md#craft)\n")
    return tmp_path


def test_shipped_manifest_conforms_to_the_official_schema():
    manifest = json.loads((ROOT / "implementations/plugins/csp/plugin.json").read_text())
    Draft202012Validator.check_schema(SCHEMA)
    Draft202012Validator(SCHEMA).validate(manifest)
    assert builder.build(ROOT, check=True) == []
    catalog = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    entry = next(plugin for plugin in catalog["plugins"] if plugin["name"] == manifest["name"])
    assert (ROOT / entry["source"]["path"]).resolve() == (ROOT / "implementations/plugins/csp").resolve()


@pytest.mark.parametrize(
    "skill",
    sorted((ROOT / "implementations/plugins/csp/skills").glob("*/SKILL.md")),
)
def test_shipped_skill_identity_conforms_to_agent_skills(skill: Path):
    metadata = yaml.safe_load(skill.read_text().split("---", 2)[1])
    name = metadata["name"]
    assert name == skill.parent.name
    assert 1 <= len(name) <= 64
    assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
    assert 1 <= len(metadata["description"]) <= 1024
    if "compatibility" in metadata:
        assert 1 <= len(metadata["compatibility"]) <= 500


def test_standalone_install_contains_references_and_preserves_the_source(source: Path, tmp_path: Path):
    package = source / "implementations/plugins/csp"
    references = package / "references"
    references.symlink_to("../../clients/cli/docs")
    original = (source / "implementations/clients/cli/docs/commands/craft.md").read_bytes()

    assert builder.build(source, check=True) == [references]
    assert references.is_symlink()
    builder.build(source, check=False)
    installed = tmp_path / "installed"
    shutil.copytree(package, installed)

    assert not references.is_symlink()
    assert (source / "implementations/clients/cli/docs/commands/craft.md").read_bytes() == original
    assert {p.relative_to(installed / "references").as_posix() for p in (installed / "references").rglob("*.md")} == {
        "commands/craft.md",
        "workspace/servers.yml.md",
    }
    assert (
        "[Workspace](../workspace/servers.yml.md#servers)" in (installed / "references/commands/craft.md").read_text()
    )
    assert "[Command](../commands/craft.md#craft)" in (installed / "references/workspace/servers.yml.md").read_text()
    assert (
        "https://github.com/example/csp/blob/main/specification/spec/data-model.md#craft"
        in (installed / "references/commands/craft.md").read_text()
    )
    assert not any(path.is_symlink() for path in installed.rglob("*"))
    Draft202012Validator(SCHEMA).validate(json.loads((installed / "plugin.json").read_text()))


def test_changed_and_removed_sources_require_regeneration(source: Path):
    builder.build(source, check=False)
    package = source / "implementations/plugins/csp"
    (source / "implementations/clients/cli/docs/workspace/servers.yml.md").write_text("# Servers\n")
    legacy = package / ".claude-plugin/plugin.json"
    manifest = json.loads(legacy.read_text())
    manifest["version"] = "0.15.0"
    legacy.write_text(json.dumps(manifest))

    assert set(builder.build(source, check=True)) == {
        package / "plugin.json",
        package / "references/commands/craft.md",
        package / "references/workspace/servers.yml.md",
    }
    builder.build(source, check=False)
    assert not (package / "references/commands/craft.md").exists()
    assert json.loads((package / "plugin.json").read_text())["version"] == "0.15.0"
    assert builder.build(source, check=True) == []


def test_regeneration_removes_obsolete_nested_reference_directories(source: Path):
    builder.build(source, check=False)
    references = source / "implementations/plugins/csp/references"
    obsolete = references / "reference/workspace/servers.yml.md"
    obsolete.parent.mkdir(parents=True)
    obsolete.write_text("old generated reference")

    assert builder.build(source, check=True) == [obsolete]
    builder.build(source, check=False)
    assert not (references / "reference").exists()
    assert (references / "workspace/servers.yml.md").is_file()


def test_reference_directory_cannot_redirect_writes_outside_the_package(source: Path):
    package = source / "implementations/plugins/csp"
    references = package / "references"
    references.mkdir()
    (references / "commands").symlink_to(source / "implementations/clients/cli/docs/commands")

    with pytest.raises(ValueError, match="escapes plugin root"):
        builder.build(source, check=False)


def test_missing_reference_sources_fail_without_deleting_the_existing_package(source: Path):
    builder.build(source, check=False)
    reference = source / "implementations/plugins/csp/references/commands/craft.md"
    original = reference.read_bytes()
    shutil.rmtree(source / "implementations/clients/cli/docs")

    with pytest.raises(ValueError, match="CLI reference sources are missing"):
        builder.build(source, check=False)
    assert reference.read_bytes() == original


def test_missing_linked_page_fails_before_updating_the_package(source: Path):
    builder.build(source, check=False)
    (source / "implementations/clients/cli/docs/commands/craft.md").unlink()

    with pytest.raises(ValueError, match="Missing or invalid linked CLI page: .*commands/craft.md"):
        builder.build(source, check=False)
    assert (source / "implementations/plugins/csp/references/commands/craft.md").is_file()
