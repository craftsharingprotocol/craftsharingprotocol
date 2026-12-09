"""Tests for implementations/plugins/csp/scripts/open_issue.sh body transport.

The body is Markdown that routinely contains backticks, `$` and angle-bracket
placeholders. It must reach `gh issue create` byte for byte.
"""

from __future__ import annotations

from pathlib import Path

import pytest

BODY = "Run `echo INJECTED` in SKILL.md with $HOME and <invalid-name> | cat\n\n```bash\nls `pwd`\n```"


@pytest.fixture
def fake_gh(bin_dir: Path, tmp_path: Path) -> Path:
    captured = tmp_path / "gh-body.txt"
    stub = bin_dir / "gh"
    stub.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = "api" ]; then echo octocat; exit 0; fi\n'
        "while [ $# -gt 0 ]; do\n"
        f'  if [ "$1" = "--body" ]; then printf %s "$2" > {captured}; fi\n'
        "  shift\n"
        "done\n"
        "echo https://example.test/issues/1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return captured


def _env(tmp_path: Path) -> dict[str, str]:
    return {"CSP_WORKSPACE": str(tmp_path / ".csp")}


def test_body_file_from_stdin_is_preserved(fake_gh: Path, run_script, tmp_path: Path) -> None:
    result = run_script(
        "scripts/open_issue.sh", "--label", "bug", "--body-file", "-", "title", stdin=BODY, env=_env(tmp_path)
    )

    assert result.returncode == 0, result.stderr
    assert fake_gh.read_text().startswith(BODY)
    assert "| GitHub user | `octocat` |" in fake_gh.read_text()


def test_body_file_from_path_is_preserved(fake_gh: Path, run_script, tmp_path: Path) -> None:
    body_path = tmp_path / "body.md"
    body_path.write_text(BODY, encoding="utf-8")

    result = run_script(
        "scripts/open_issue.sh", "--label", "bug", "--body-file", str(body_path), "title", env=_env(tmp_path)
    )

    assert result.returncode == 0, result.stderr
    assert fake_gh.read_text().startswith(BODY)


def test_empty_body_file_is_rejected(fake_gh: Path, run_script, tmp_path: Path) -> None:
    result = run_script("scripts/open_issue.sh", "--body-file", "-", "title", stdin="", env=_env(tmp_path))

    assert result.returncode != 0
    assert not fake_gh.exists()
