"""Ask the real Devin CLI what it kept from each packaged skill's frontmatter.

Devin parses `allowed-tools` and silently drops every value it does not
recognize, keeping only `exec`, `read`, `edit`, `grep`, and `glob`. A
Claude-shaped list such as `Bash(csp craft *), Read, Agent, AskUserQuestion`
therefore collapses to `read`, which would leave an installed skill unable to
run the csp CLI at all. Reading the docs does not reveal this; asking the
binary does.

Each test stages one skill into a scratch project and runs the CLI there, so
nothing has to be installed and the real shipped file is what gets checked.
Skips when devin is absent, and skips rather than fails when the CLI cannot run
here or changes its output format.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS_DIR = REPO_ROOT / "implementations/plugins/csp" / "skills"

DEVIN_BIN = shutil.which("devin")

pytestmark = pytest.mark.skipif(DEVIN_BIN is None, reason="devin CLI not installed")

# Verified against devin 3000.6.14 and 3000.10.21.
# Claude tool -> the Devin tool that provides the same capability.
CLAUDE_TO_DEVIN = {"Bash": "exec", "Read": "read", "Write": "edit", "Edit": "edit", "Glob": "glob", "Grep": "grep"}


def _skill_names() -> list[str]:
    if not SKILLS_DIR.is_dir():
        return []
    return sorted(p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md"))


def _declared_tools(name: str) -> list[str]:
    text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(r"^allowed-tools: (.+)$", text, re.M)
    return [entry.strip() for entry in match.group(1).split(",")] if match else []


def _expected_devin_tools(name: str) -> set[str]:
    expected = set()
    for entry in _declared_tools(name):
        head = re.match(r"[A-Za-z]+", entry)
        if head and (devin := CLAUDE_TO_DEVIN.get(head.group(0))):
            expected.add(devin)
    return expected


def _show(project: Path, name: str) -> str | None:
    """Report what Devin kept for a skill staged under `project`, or None to skip."""
    proc = subprocess.run(  # noqa: S603
        [str(DEVIN_BIN), "skills", "show", name],
        capture_output=True,
        text=True,
        cwd=str(project),
        timeout=90,
    )
    if proc.returncode != 0:
        pytest.skip(f"devin skills show exited {proc.returncode}: {proc.stderr.strip()[:200]}")
    for line in proc.stdout.splitlines():
        if line.startswith("Allowed tools:"):
            return line[len("Allowed tools:") :].strip()
    return None


def _stage(project: Path, name: str, source: Path) -> None:
    target = project / ".devin" / "skills" / name
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, target / "SKILL.md")


@pytest.mark.parametrize("name", _skill_names())
def test_devin_keeps_a_usable_tool_set_for_every_skill(name: str, tmp_path: Path) -> None:
    expected = _expected_devin_tools(name)
    if not expected:
        pytest.skip(f"{name} declares no allowed-tools")

    _stage(tmp_path, name, SKILLS_DIR / name / "SKILL.md")
    reported = _show(tmp_path, name)
    if reported is None:
        pytest.skip("unrecognized `devin skills show` output")

    kept = {tool.strip() for tool in reported.split(",") if tool.strip()}
    missing = expected - kept
    assert not missing, (
        f"{name}: Devin dropped {sorted(missing)} and kept {sorted(kept)}. "
        f"Add the lowercase Devin tool names to allowed-tools."
    )


def test_a_claude_only_tool_list_collapses_to_read_only(tmp_path: Path) -> None:
    """Characterizes why the lowercase names are needed.

    If this ever fails because Devin started understanding Claude-shaped
    entries, the duplication in every skill's allowed-tools can be dropped.
    """
    staged = tmp_path / ".devin" / "skills" / "zz-claude-only"
    staged.mkdir(parents=True)
    (staged / "SKILL.md").write_text(
        "---\n"
        "name: zz-claude-only\n"
        "description: probe\n"
        "allowed-tools: Bash(csp craft *), Agent, AskUserQuestion\n"
        "---\n\nprobe\n",
        encoding="utf-8",
    )

    reported = _show(tmp_path, "zz-claude-only")
    if reported is None:
        pytest.skip("unrecognized `devin skills show` output")

    assert "exec" not in reported, f"Devin now understands Bash(...) entries: {reported!r}"
