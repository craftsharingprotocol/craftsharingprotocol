"""Run the production GitHub backend against deterministic simulated Git objects."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from csp_bench import Corpus, Target, rpc_target
from csp_sdk.model.identity import StoreUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.store import CRAFTS_DIR, ROOT, STORE_METADATA_FILENAME, STORE_README_FILENAME
from csp_sdk.toolbox.file_store import revision_root

from csp_backend_github.factory import BackendFactory
from csp_backend_github.testing.fake_github import FakeGitHub


@contextmanager
def open_backend(corpus: Corpus, cache_dir: Path, delay_ms: float) -> Iterator[Target]:
    """Seed immutable files before constructing the measured production factory."""
    counts = {"foreground_reads": 0}

    class MeasuredGitHub(FakeGitHub):
        def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
            counts["foreground_reads"] += 1
            if delay_ms:
                time.sleep(delay_ms / 1000)
            return super().request(endpoint, method, body)

    api = MeasuredGitHub()
    stores = tuple(StoreUri(f"csp+https://github.com/alice/store{number}") for number in range(corpus.stores))
    for offset, store in enumerate(stores):
        files = {
            ROOT + STORE_METADATA_FILENAME: corpus.store_metadata(store),
            ROOT + STORE_README_FILENAME: b'---\ncsp_spec: "0.19.0"\n---\nhttps://craftsharingprotocol.org/\n',
        }
        for number in range(offset, corpus.crafts, corpus.stores):
            index = corpus.index(store, number)
            files[f"{ROOT}{CRAFTS_DIR}/{index.id}/{CRAFT_INDEX_FILENAME}"] = index.raw
            files.update(
                {
                    revision_root(index.id, index.default_revision_digest) + file.path: file.content
                    for file in corpus.revision(number).files
                }
            )
        api.seed(f"alice/store{offset}", files)
    factory = BackendFactory()
    started = time.perf_counter()
    backend = factory.github(apis={"github.com": api}, cache_dir=cache_dir)
    startup_ms = (time.perf_counter() - started) * 1000

    def metrics() -> dict[str, int | float | None]:
        files = [path.stat() for path in cache_dir.rglob("*") if path.is_file()]
        return {
            **counts,
            "backend_setup_ms": startup_ms,
            "disk_files": len(files),
            "disk_logical_bytes": sum(file.st_size for file in files),
            "disk_allocated_bytes": sum(file.st_blocks * 512 for file in files)
            if all(hasattr(file, "st_blocks") for file in files)
            else None,
        }

    def reset() -> None:
        counts.update(foreground_reads=0)

    try:
        yield rpc_target(
            backend,
            stores,
            environment="simulated GitHub API; real local disk",
            reset_metrics=reset,
            metrics=metrics,
        )
    finally:
        factory.close()
