"""The harness finds the checkout it lives in, and says so when it isn't in one."""

from __future__ import annotations

from pathlib import Path

import pytest

from csp_e2e import repo
from csp_e2e.repo import REPO_MARKERS, repo_root


def test_the_harness_finds_the_checkout_it_lives_in() -> None:
    root = repo_root()

    assert (root / "tools" / "e2e" / "pyproject.toml").is_file()
    assert Path(__file__).resolve().is_relative_to(root)


def test_outside_a_checkout_the_error_names_what_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    present, *missing = REPO_MARKERS
    (tmp_path / present).mkdir(parents=True)
    monkeypatch.setattr(repo, "_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="not running from a CSP checkout") as raised:
        repo_root()

    assert all(marker in str(raised.value) for marker in missing)
    assert present not in str(raised.value)
