"""Compare cold, warm and restarted store resolution over simulated GitHub."""

import argparse
import hashlib
import json
import platform
import statistics
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from csp_bench import Corpus
from csp_bench.corpus import encode
from csp_bench.target import Target
from csp_sdk.model.store import store_metadata_digest

from benchmarks.github import open_backend
from csp_backend_github.testing.fake_github import FakeGitHub


def run(crafts: int, rounds: int, delay_ms: float) -> dict:
    """Time RPC resolution after setup and verify every complete response."""
    corpus = Corpus(crafts=crafts)
    samples: dict[str, list[dict]] = {state: [] for state in ("cold", "warm", "restarted")}
    traffic: list[tuple[int, int]] = []
    request = FakeGitHub.request

    def measured(api: FakeGitHub, endpoint: str, method: str = "GET", body: dict | None = None) -> dict:
        result = request(api, endpoint, method, body)
        traffic.append((len(encode({"endpoint": endpoint, "method": method, "body": body})), len(encode(result))))
        return result

    def measure(target: Target, state: str) -> None:
        raw = encode(
            {"jsonrpc": "2.0", "id": 1, "method": "stores/resolve", "params": {"store_uri": str(target.stores[0])}}
        )
        metadata = corpus.store_metadata(target.stores[0])
        expected = {
            "store": {
                "metadata": {key: value for key, value in json.loads(metadata).items() if key != "csp_spec"},
                "metadata_digest": store_metadata_digest(metadata),
                "audience": {"scope": "personal"},
                "browser_url": "https://github.com/alice/store0",
            },
        }
        traffic.clear()
        target.reset_metrics()
        started = time.perf_counter()
        response = target.request(raw)
        elapsed = (time.perf_counter() - started) * 1000
        decoded = json.loads(response)
        if decoded != {"jsonrpc": "2.0", "id": 1, "result": expected}:
            raise ValueError(f"{state} resolution returned unexpected output: {decoded}")
        samples[state].append(
            {
                "elapsed_ms": elapsed,
                "api_calls": len(traffic),
                "api_request_json_bytes": sum(sent for sent, _ in traffic),
                "api_response_json_bytes": sum(received for _, received in traffic),
                "rpc_response_bytes": len(response),
                "rpc_response_sha256": hashlib.sha256(response).hexdigest(),
            }
        )

    with patch.object(FakeGitHub, "request", measured), TemporaryDirectory() as directory:
        for number in range(rounds):
            cache = Path(directory) / str(number)
            with open_backend(corpus, cache, delay_ms) as target:
                measure(target, "cold")
                measure(target, "warm")
            with open_backend(corpus, cache, delay_ms) as target:
                measure(target, "restarted")
    return {
        "crafts": crafts,
        "corpus_sha256": corpus.fingerprint(),
        "median": {
            state: {
                key: statistics.median(sample[key] for sample in values)
                for key in values[0]
                if key != "rpc_response_sha256"
            }
            for state, values in samples.items()
        },
        "samples": samples,
    }


def main() -> None:
    """Print comparable JSON measurements with explicit source and delay labels."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--crafts", type=int, nargs="+", default=[1, 50, 500])
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--delay-ms", type=float, default=10)
    args = parser.parse_args()
    if args.rounds < 1 or not 0 <= args.delay_ms < float("inf"):
        parser.error("rounds must be positive and delay-ms must be finite and nonnegative")
    sys.stdout.write(
        json.dumps(
            {
                "revision": args.revision,
                "environment": "simulated GitHub API; real local disk; setup excluded; no HTTP headers or compression",
                "python": platform.python_version(),
                "platform": platform.platform(),
                "rounds": args.rounds,
                "delay_ms": args.delay_ms,
                "workloads": [run(crafts, args.rounds, args.delay_ms) for crafts in args.crafts],
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
