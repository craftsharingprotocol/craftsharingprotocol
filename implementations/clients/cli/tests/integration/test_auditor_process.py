"""Bounded auditor subprocess execution."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from csp.formats.auditors import MAX_RESPONSE_BYTES
from csp.providers import auditor_process
from csp.providers.auditor_process import MAX_STDERR_BYTES, SubprocessAuditorRunner
from csp.providers.protocols import AuditorExecutionError


@pytest.fixture
def registry_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "registry dir"
    directory.mkdir()
    return directory


def _run(directory: Path, script: str, *, stdin: bytes = b"{}", timeout: float = 10) -> bytes:
    (directory / "auditor.sh").write_text(script)
    return SubprocessAuditorRunner().run(["bash", "auditor.sh"], cwd=directory, stdin=stdin, timeout=timeout)


def _gone(pid: int, within: float = 5) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_sends_the_request_on_stdin_from_the_registry_directory(registry_dir: Path) -> None:
    out = _run(registry_dir, 'cat > received.json\nprintf "%s" "$PWD"\n', stdin=b'{"schema_version": 1}')
    assert out.decode() == str(registry_dir)
    assert (registry_dir / "received.json").read_bytes() == b'{"schema_version": 1}'


def test_a_nonzero_exit_fails_even_with_valid_output(registry_dir: Path) -> None:
    script = 'echo \'{"schema_version":1,"cleared":true,"findings":[],"message":""}\'\necho broken >&2\nexit 3\n'
    with pytest.raises(AuditorExecutionError, match=r"exited with status 3\nbroken"):
        _run(registry_dir, script)


def test_a_missing_executable_fails_to_start(registry_dir: Path) -> None:
    with pytest.raises(AuditorExecutionError, match="could not start ./missing"):
        SubprocessAuditorRunner().run(["./missing"], cwd=registry_dir, stdin=b"{}", timeout=5)


def test_a_signal_is_an_execution_failure(registry_dir: Path) -> None:
    with pytest.raises(AuditorExecutionError, match="killed by signal 9"):
        _run(registry_dir, "kill -9 $$\n")


def test_a_timeout_kills_the_process_tree(registry_dir: Path) -> None:
    started = time.monotonic()
    with pytest.raises(AuditorExecutionError, match="timed out after 0.5 seconds"):
        _run(registry_dir, "sleep 300 &\necho $! > child.pid\nwait\n", timeout=0.5)
    assert time.monotonic() - started < 5
    assert _gone(int((registry_dir / "child.pid").read_text()))


def test_background_children_are_killed_after_a_normal_exit(registry_dir: Path) -> None:
    started = time.monotonic()
    assert _run(registry_dir, "sleep 300 &\necho $! > child.pid\necho done\n") == b"done\n"
    assert time.monotonic() - started < 5
    assert _gone(int((registry_dir / "child.pid").read_text()))


def test_stdout_over_the_limit_fails_without_reading_it_all(registry_dir: Path) -> None:
    started = time.monotonic()
    with pytest.raises(AuditorExecutionError, match=f"more than {MAX_RESPONSE_BYTES} bytes"):
        _run(registry_dir, "while :; do head -c 65536 /dev/zero; done\n")
    assert time.monotonic() - started < 5


def test_stdout_at_the_limit_is_accepted(registry_dir: Path) -> None:
    assert len(_run(registry_dir, f"head -c {MAX_RESPONSE_BYTES} /dev/zero\n")) == MAX_RESPONSE_BYTES


def test_noisy_stderr_is_drained_and_truncated(registry_dir: Path) -> None:
    assert _run(registry_dir, "head -c 5000000 /dev/zero | tr '\\0' x >&2\necho ok\n") == b"ok\n"
    with pytest.raises(AuditorExecutionError) as failure:
        _run(registry_dir, "head -c 5000000 /dev/zero | tr '\\0' x >&2\nexit 1\n")
    assert str(failure.value).split("\n", 1)[1] == "x" * MAX_STDERR_BYTES


def test_an_auditor_that_ignores_a_large_request_does_not_deadlock(registry_dir: Path) -> None:
    assert _run(registry_dir, "echo ok\n", stdin=b"x" * 5_000_000) == b"ok\n"


def test_an_escaped_process_holding_output_fails_the_run(registry_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auditor_process, "_DRAIN_SECONDS", 0.5)
    escape = "import os, time; os.setsid(); open('escaped.pid', 'w').write(str(os.getpid())); time.sleep(60)"
    script = f"'{sys.executable}' -c \"{escape}\" &\nwhile [ ! -s escaped.pid ]; do sleep 0.05; done\necho done\n"
    try:
        with pytest.raises(AuditorExecutionError, match="holding its output open"):
            _run(registry_dir, script)
    finally:
        os.kill(int((registry_dir / "escaped.pid").read_text()), 9)


def _program(directory: Path, name: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    program = directory / name
    program.write_text("#!/bin/sh\nprintf ok\n")
    program.chmod(0o755)


@pytest.mark.parametrize(
    ("path_entries", "where", "found"),
    [
        (["bin"], "bin", True),
        ([""], ".", True),
        (["elsewhere", "bin"], "bin", True),
        (["bin"], "other", False),
        (["absolute"], "absolute", True),
    ],
    ids=["relative-entry", "empty-entry", "second-entry", "no-match", "absolute-entry"],
)
def test_the_readiness_lookup_matches_the_runner_for_every_path_entry(
    registry_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path_entries: list[str],
    where: str,
    found: bool,
) -> None:
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    absolute = tmp_path / "absolute"
    entries = [str(absolute) if entry == "absolute" else entry for entry in path_entries]
    monkeypatch.setenv("PATH", os.pathsep.join(entries))
    target = absolute if where == "absolute" else registry_dir / where
    if where == "other":
        target = registry_dir / "other"
    _program(target, "custom-auditor")

    resolved = auditor_process.resolve_executable("custom-auditor", registry_dir)

    assert (resolved is not None) is found
    if found:
        out = SubprocessAuditorRunner().run(["custom-auditor"], cwd=registry_dir, stdin=b"{}", timeout=10)
        assert out == b"ok"
    else:
        with pytest.raises(AuditorExecutionError, match="could not start"):
            SubprocessAuditorRunner().run(["custom-auditor"], cwd=registry_dir, stdin=b"{}", timeout=10)


def test_a_program_in_the_callers_directory_is_not_found_through_a_relative_entry(
    registry_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = tmp_path / "caller"
    _program(caller / "bin", "custom-auditor")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "bin")
    assert auditor_process.resolve_executable("custom-auditor", registry_dir) is None
