"""Bounded auditor subprocesses on macOS and Linux."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO

from csp.formats.auditors import MAX_RESPONSE_BYTES
from csp.providers.protocols import AuditorExecutionError, AuditorRunner

MAX_STDERR_BYTES = 65_536
_CHUNK = 65_536
_DRAIN_SECONDS = 5.0


def resolve_executable(executable: str, cwd: Path) -> Path | None:
    """Find the program the runner would start for *executable*, or ``None`` when there is none.

    A name containing a slash resolves against *cwd*. A bare name is looked up on ``PATH``.
    The runner starts the program after changing into *cwd*, so a relative ``PATH`` entry, and
    an empty one, are relative to *cwd*, not to the caller's directory.
    """
    directories = [cwd] if "/" in executable else [cwd / entry for entry in os.get_exec_path()]
    for directory in directories:
        path = directory / executable
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


class SubprocessAuditorRunner(AuditorRunner):
    """Run argv directly in its own process group with the caller's environment."""

    def run(self, command: list[str], *, cwd: Path, stdin: bytes, timeout: float) -> bytes:
        try:
            process = subprocess.Popen(  # noqa: S603
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            raise AuditorExecutionError(f"could not start {command[0]}: {exc.strerror or exc}") from None
        assert process.stdin and process.stdout and process.stderr  # noqa: S101
        stdout, stderr = bytearray(), bytearray()
        overflow = threading.Event()

        def stdout_full() -> None:
            overflow.set()
            _kill_group(process.pid)

        threads = [
            threading.Thread(target=_write, args=(process.stdin, stdin), daemon=True),
            threading.Thread(
                target=_drain, args=(process.stdout, stdout, MAX_RESPONSE_BYTES, stdout_full), daemon=True
            ),
            threading.Thread(target=_drain, args=(process.stderr, stderr, MAX_STDERR_BYTES, None), daemon=True),
        ]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            # The group keeps the leader's id reserved while any member is alive, so
            # this reaches only processes the auditor started.
            _kill_group(process.pid)
            process.wait()
        for thread in threads:
            thread.join(_DRAIN_SECONDS)
        stuck = any(thread.is_alive() for thread in threads)
        for stream in (process.stdout, process.stderr):
            if not stuck:
                stream.close()

        def failure(reason: str) -> AuditorExecutionError:
            detail = stderr.decode("utf-8", errors="replace").strip()
            return AuditorExecutionError(f"{reason}\n{detail}" if detail else reason)

        if overflow.is_set():
            raise failure(f"wrote more than {MAX_RESPONSE_BYTES} bytes to stdout")
        if timed_out:
            raise failure(f"timed out after {timeout:g} seconds")
        if stuck:
            raise failure("left a process holding its output open")
        if process.returncode < 0:
            raise failure(f"was killed by signal {-process.returncode}")
        if process.returncode != 0:
            raise failure(f"exited with status {process.returncode}")
        return bytes(stdout)


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _write(stream: IO[bytes], data: bytes) -> None:
    # An auditor may exit without reading its request.
    with contextlib.suppress(OSError, ValueError):
        stream.write(data)
    with contextlib.suppress(OSError, ValueError):
        stream.close()


def _drain(stream: IO[bytes], buffer: bytearray, limit: int, on_overflow: Callable[[], None] | None) -> None:
    fd = stream.fileno()
    while chunk := os.read(fd, _CHUNK):
        room = limit - len(buffer)
        buffer.extend(chunk[: max(room, 0)])
        if len(chunk) > room and on_overflow is not None:
            on_overflow()
            return
