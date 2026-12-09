"""Shared fixtures for SDK model verification."""

import subprocess
from collections.abc import Iterator

import pytest
from helpers import build_revision
from hypothesis import settings

from csp_sdk.client import transport as transport_module
from csp_sdk.model.revision import RevisionFiles

settings.register_profile(
    "regular", max_examples=100, derandomize=True, deadline=None, print_blob=True, suppress_health_check=()
)
settings.register_profile(
    "properties",
    parent=settings.get_profile("default"),
    max_examples=1000,
    derandomize=False,
    deadline=None,
    print_blob=True,
)
settings.load_profile("regular")


@pytest.fixture
def revision() -> tuple[RevisionFiles, str]:
    """Provide a fresh valid bundle and its expected manifest digest."""
    return build_revision()


@pytest.fixture(name="children")
def child_processes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[bytes]]]:
    """Capture actual child handles for portable, non-signalling cleanup assertions."""
    real_popen = subprocess.Popen
    processes: list[subprocess.Popen[bytes]] = []

    def spawn(command: tuple[str, ...], **kwargs: object) -> subprocess.Popen[bytes]:
        process = real_popen(command, **kwargs)  # Test-controlled argv.
        processes.append(process)
        return process

    monkeypatch.setattr(transport_module.subprocess, "Popen", spawn)
    yield processes
    for process in processes:
        if process.poll() is None:
            process.kill()
            process.wait()
