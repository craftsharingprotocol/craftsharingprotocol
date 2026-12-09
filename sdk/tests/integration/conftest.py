"""Identify the explicitly selected specification revision before integration checks."""

import os
import shutil
import subprocess

import pytest


def pytest_configure() -> None:
    """Reject a missing or different specification checkout instead of selecting one implicitly."""
    source = os.environ.get("CSP_SPEC_ROOT")
    expected = os.environ.get("CSP_SPEC_REVISION")
    if not source or not expected:
        raise pytest.UsageError("Set CSP_SPEC_ROOT and CSP_SPEC_REVISION to the selected specification checkout")
    executable = shutil.which("git")
    if executable is None:
        raise pytest.UsageError("Specification integration requires git to identify the selected revision")
    result = subprocess.run(  # noqa: S603
        [executable, "-C", source, "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    if result.returncode or result.stdout.strip() != expected:
        raise pytest.UsageError("The specification checkout does not match CSP_SPEC_REVISION")
