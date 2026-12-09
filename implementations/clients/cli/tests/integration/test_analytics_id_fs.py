"""AnalyticsIdFileSystemProvider: exclusive creation, corruption repair, and the create race."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from csp.workspace.providers.analytics_id_fs import AnalyticsIdFileSystemProvider

_RESOLVER = """
import sys
from pathlib import Path
from csp.workspace.providers.analytics_id_fs import AnalyticsIdFileSystemProvider

cache = Path(sys.argv[1])
print(AnalyticsIdFileSystemProvider(cache).resolve())
"""


def test_resolve_creates_and_persists_an_id(tmp_path: Path) -> None:
    provider = AnalyticsIdFileSystemProvider(tmp_path)
    resolved = provider.resolve()
    assert (tmp_path / "id").read_text(encoding="utf-8") == resolved


def test_resolve_is_stable_across_calls(tmp_path: Path) -> None:
    provider = AnalyticsIdFileSystemProvider(tmp_path)
    assert provider.resolve() == provider.resolve()


def test_resolve_replaces_a_corrupt_cached_value(tmp_path: Path) -> None:
    cache_file = tmp_path / "id"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("not-a-valid-id", encoding="utf-8")

    resolved = AnalyticsIdFileSystemProvider(tmp_path).resolve()

    assert cache_file.read_text(encoding="utf-8") == resolved


def test_concurrent_resolve_from_separate_processes_all_agree(tmp_path: Path) -> None:
    """A create-race loser must never report an id that isn't the one actually persisted.

    Regression test: ``open(O_CREAT | O_EXCL)`` followed by a separate write left
    a window where the file existed but was still empty. A process losing the
    race in that exact window would read the empty file, mistake it for
    corrupt, and overwrite the winner's not-yet-written id with its own -- so
    the winner would return an id that was no longer what got persisted.

    Real subprocesses, not threads: the race is between separate file
    descriptors racing ``os.link``, which only separate processes exercise.
    """
    cache = tmp_path / "analytics"
    workers = 8
    procs = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _RESOLVER, str(cache)],
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(workers)
    ]
    outputs = [proc.communicate(timeout=60)[0].strip() for proc in procs]
    assert all(proc.returncode == 0 for proc in procs)

    persisted = AnalyticsIdFileSystemProvider(cache).resolve()
    assert set(outputs) == {persisted}, "every process must report exactly the id that ended up on disk"
