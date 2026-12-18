"""``gh_run`` passes its timeout to the subprocess and treats expiry as a failure."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest

from csp.providers.github.gh import gh_run, published_release_tags


def test_timeout_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    check_output = Mock(return_value=b"ok")
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", check_output)

    assert gh_run(["gh", "api", "user"]) == b"ok"
    assert check_output.call_args.kwargs["timeout"] is None


def test_timeout_is_passed_to_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    check_output = Mock(return_value=b"ok")
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", check_output)

    gh_run(["gh", "api", "user"], timeout=2.5)

    assert check_output.call_args.kwargs["timeout"] == 2.5


def test_expired_timeout_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    expired = subprocess.TimeoutExpired(["gh", "api", "user"], 2.5)
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", Mock(side_effect=expired))

    assert gh_run(["gh", "api", "user"], timeout=2.5) is None


def test_published_release_tags_forwards_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    check_output = Mock(return_value=b"v0.6.0\nv0.5.0\n")
    monkeypatch.setattr("csp.providers.github.gh.subprocess.check_output", check_output)

    assert published_release_tags("owner/repo", timeout=5.0) == ["v0.6.0", "v0.5.0"]
    assert check_output.call_args.kwargs["timeout"] == 5.0
