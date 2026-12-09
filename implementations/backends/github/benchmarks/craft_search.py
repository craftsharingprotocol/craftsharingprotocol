"""Measure exact Craft discovery over maintained catalogs and simulated GitHub."""

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from csp_bench import Corpus, Target, rpc_target
from csp_bench.corpus import encode
from csp_sdk.backend import LifecycleChange
from csp_sdk.backend.contracts import MAX_SEARCH_LIMIT
from csp_sdk.model.catalog import CRAFT_CATALOG_FILENAME, catalog_document
from csp_sdk.model.identity import CraftUri, StoreUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.model.publication import prepare_revision
from csp_sdk.model.revision import catalog_summary
from csp_sdk.model.store import CRAFTS_DIR, ROOT, STORE_METADATA_FILENAME
from csp_sdk.toolbox.file_store import revision_root

from csp_backend_github.factory import BackendFactory
from csp_backend_github.repository import Repository, Snapshot
from csp_backend_github.testing.fake_github import FakeGitHub


class MeasuredGitHub(FakeGitHub):
    """Capture logical response sizes and model a fixed delay per API call."""

    def __init__(self, delay_ms: float) -> None:
        super().__init__()
        self.delay = delay_ms / 1000
        self.responses: list[dict] = []

    def request(self, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        """Record responses outside the transport's own call log."""
        if self.delay:
            time.sleep(self.delay)
        result = super().request(endpoint, method, body)
        self.responses.append(result)
        return result


def seed_catalog(api: FakeGitHub, store: StoreUri, name: str, corpus: Corpus) -> str:
    """Seed a published catalog bound to its store's authoritative index blobs."""
    metadata = corpus.store_metadata(store)
    files = {ROOT + STORE_METADATA_FILENAME: metadata}
    summaries = {}
    for number in range(corpus.crafts):
        index = corpus.index(store, number)
        revision = corpus.revision(number)
        files[f"{ROOT}{CRAFTS_DIR}/{index.id}/{CRAFT_INDEX_FILENAME}"] = index.raw
        prefix = revision_root(index.id, index.default_revision_digest)
        files.update({prefix + file.path: file.content for file in revision.files})
        summaries[index.id] = catalog_summary(index, prepare_revision(revision, index.id))
    catalog = catalog_document(store, summaries)
    files[ROOT + CRAFT_CATALOG_FILENAME] = catalog
    api.seed(name, files)
    head = api.repos[name]["head"]
    tree = api.commits[head]["tree"]["sha"]
    snapshot = Snapshot(
        store,
        f"repos/{name}",
        "main",
        head,
        tree,
        api.trees[tree],
        api.actor,
        "private",
        writable=True,
        metadata=metadata,
    )
    api.commits[head]["message"] = f"CSP-Catalog-v1: {Repository.catalog_fingerprint(snapshot, catalog)}"
    return next(iter(summaries.values()))["default_revision_digest"]


def measure(target: Target, api: MeasuredGitHub, identity: str, expected: dict[str, str], *, browse: bool) -> dict:
    """Time one RPC and client selection, then check the expected store and digest pairs."""
    params: dict[str, object] = {"store_uris": [str(store) for store in target.stores], "limit": MAX_SEARCH_LIMIT}
    if not browse:
        params["filters"] = {"id": identity}
    raw = encode({"jsonrpc": "2.0", "id": 1, "method": "crafts/search", "params": params})
    api.calls.clear()
    api.responses.clear()
    started = time.perf_counter()
    response = target.request(raw)
    result = json.loads(response)["result"]
    hits = result["hits"]
    selected = [hit["craft"] for hit in hits if hit["craft"]["id"] == identity]
    elapsed = (time.perf_counter() - started) * 1000
    seen = {craft["uri"]: craft["default_revision_digest"] for craft in selected}
    if (
        seen != expected
        or len(selected) != len(expected)
        or result["errors"]
        or result["skipped"]
        or (not browse and len(hits) != len(expected))
    ):
        raise ValueError(f"unexpected search result: {seen}, {result['errors']}, {result['skipped']}")
    return {
        "elapsed_ms": elapsed,
        "api_calls": len(api.calls),
        "api_request_json_bytes": sum(len(encode(call)) for call in api.calls),
        "api_response_json_bytes": sum(len(encode(result)) for result in api.responses),
        "rpc_response_bytes": len(response),
        "rpc_hits": len(hits),
        "selected_hits": len(seen),
    }


def run(crafts: int, store_count: int, rounds: int, delay_ms: float, *, browse: bool) -> dict:
    """Measure independent cold, warm, and changed-head sequences."""
    corpus = Corpus(crafts=crafts)
    identity = corpus.identity(0)
    names = [f"alice/store{number}" for number in range(store_count)]
    stores = tuple(StoreUri(f"csp+https://github.com/{name}") for name in names)
    selected = CraftUri(stores[0], identity)
    samples: dict[str, list[dict]] = {state: [] for state in ("cold", "warm", "changed_head")}
    with TemporaryDirectory() as directory:
        for number in range(rounds):
            api = MeasuredGitHub(delay_ms)
            expected = {
                str(CraftUri(store, identity)): seed_catalog(api, store, name, corpus)
                for store, name in zip(stores, names, strict=True)
            }
            factory = BackendFactory()
            backend = factory.github(apis={"github.com": api}, cache_dir=Path(directory) / str(number))
            target = rpc_target(backend, stores, environment="simulated GitHub")
            try:
                for state in ("cold", "warm"):
                    samples[state].append(measure(target, api, identity, expected, browse=browse))
                # Revoke at one store through the backend so its catalog and head advance together.
                operations = backend.operations
                assert operations.fetch is not None
                assert operations.revoke is not None
                fetched = operations.fetch(selected)
                assert fetched is not None
                revision = expected.pop(str(selected))
                operations.revoke(
                    CraftUri(selected.store, identity, revision),
                    LifecycleChange("Benchmark revocation"),
                    fetched.index.digest,
                )
                samples["changed_head"].append(measure(target, api, identity, expected, browse=browse))
            finally:
                factory.close()
    return {
        "median": {
            state: {key: statistics.median(sample[key] for sample in values) for key in values[0]}
            for state, values in samples.items()
        },
        "samples": samples,
    }


def main() -> None:
    """Report the environment, workload, and measured samples as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--crafts", type=int, default=100, help="Crafts per store")
    parser.add_argument("--stores", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--delay-ms", type=float, default=10)
    parser.add_argument("--browse", action="store_true", help="Filter the full browse response on the client")
    args = parser.parse_args()
    if min(args.crafts, args.rounds, args.stores) < 1 or args.crafts * args.stores > MAX_SEARCH_LIMIT:
        parser.error(f"use positive counts and at most {MAX_SEARCH_LIMIT} total Crafts")
    if not 0 <= args.delay_ms < float("inf"):
        parser.error("delay-ms must be finite and nonnegative")
    sys.stdout.write(
        json.dumps(
            {
                "revision": args.revision,
                "environment": "simulated GitHub API, local disk, logical JSON sizes, setup excluded",
                "python": platform.python_version(),
                "platform": platform.platform(),
                "mode": "browse then filter" if args.browse else "exact ID search",
                "crafts_per_store": args.crafts,
                "stores": args.stores,
                "rounds": args.rounds,
                "delay_ms": args.delay_ms,
                **run(args.crafts, args.stores, args.rounds, args.delay_ms, browse=args.browse),
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
