"""Queue mutation preserves additions racing with removal or clearing."""

import multiprocessing
from pathlib import Path

import pytest

from csp.workspace.providers.telemetry_queue_fs import TelemetryQueueFileSystemProvider

FIRST = "evt_" + "a" * 32
KEPT = "evt_" + "b" * 32
ADDED = "evt_" + "c" * 32


def _mutate(directory, operation, entered, release):
    queue = TelemetryQueueFileSystemProvider(directory)

    def pause():
        entered.set()
        if not release.wait(10):
            raise TimeoutError("queue mutation was not released")

    if operation == "remove":
        original = queue._write

        def write(entries):
            pause()
            original(entries)

        queue._write = write
        queue.acknowledge_delivery([FIRST])
    else:
        original_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path == queue.path:
                pause()
            return original_unlink(path, *args, **kwargs)

        Path.unlink = unlink
        queue.clear()


def _append(directory, started, completed):
    started.set()
    TelemetryQueueFileSystemProvider(directory).append(event_name="csp.craft.loaded", event_id=ADDED, date="2026-11-07")
    completed.set()


@pytest.mark.parametrize("operation", ["remove", "clear"])
def test_append_racing_with_rewrite_survives(tmp_path: Path, operation: str):
    queue = TelemetryQueueFileSystemProvider(tmp_path)
    for event_id in (FIRST, KEPT):
        queue.append(event_name="csp.craft.loaded", event_id=event_id, date="2026-11-06")
    context = multiprocessing.get_context("spawn")
    entered, release, started, completed = (context.Event() for _ in range(4))
    drain = context.Process(target=_mutate, args=(tmp_path, operation, entered, release))
    append = context.Process(target=_append, args=(tmp_path, started, completed))
    drain.start()
    try:
        assert entered.wait(10), "queue mutation never reached its write"
        append.start()
        assert started.wait(10), "queue appender never started"
        completed.wait(0.25)
    finally:
        release.set()
        drain.join(10)
        if append.pid is not None:
            append.join(10)
        for process in (drain, append):
            if process.is_alive():
                process.terminate()
                process.join(5)
    assert drain.exitcode == append.exitcode == 0
    assert [entry["event_id"] for entry in queue.load()] == ([KEPT, ADDED] if operation == "remove" else [ADDED])
