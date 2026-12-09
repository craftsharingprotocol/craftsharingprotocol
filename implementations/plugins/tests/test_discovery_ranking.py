"""The packaged discovery procedure uses the real client ranking boundary."""

import json
import re

from csp.cli import app
from typer.testing import CliRunner

from conftest import PLUGIN_ROOT


def test_published_ranking_examples_are_validated_by_the_cli(tmp_path):
    procedure = (PLUGIN_ROOT / "skills/discover/ranking.md").read_text()
    payload, ranked = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", procedure, re.S)]
    input_file, output_file = tmp_path / "payload.json", tmp_path / "ranked.json"
    input_file.write_text(json.dumps(payload))
    output_file.write_text(json.dumps(ranked))
    result = CliRunner().invoke(
        app, ["--output", "json", "validate", str(output_file), "--candidates", str(input_file)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == ranked


def test_skills_read_existing_rubric_files_and_not_the_cli():
    linked = set()
    for path in (PLUGIN_ROOT / "skills").rglob("*.md"):
        text = path.read_text()
        assert "config get rankers" not in text, str(path)
        for match in re.finditer(r"\]\(((?:\.\./)+rankers/[a-z-]+\.md)\)", text):
            resolved = (path.parent / match[1]).resolve()
            assert resolved.is_file(), f"{path}: {match[1]}"
            linked.add(resolved.name)
    assert linked == {p.name for p in (PLUGIN_ROOT / "rankers").glob("*.md")}
