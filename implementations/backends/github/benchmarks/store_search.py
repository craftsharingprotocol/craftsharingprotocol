#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["csp-backend-github"]
# [tool.uv.sources]
# csp-backend-github = { path = ".." }
# ///
"""Measure store-search RPCs over the production HTTP transport and a simulated index."""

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

import csp_sdk
import httpx
from csp_sdk.rpc.dispatch import Dispatcher, dispatch_line

from csp_backend_github.api import HttpApi
from csp_backend_github.factory import BackendFactory

SENTENCE = "Practical resilience patterns for API clients, including retries and rate limiting."
FRAGMENT = f'  "name": "store",\n  "description": {json.dumps(SENTENCE)},\n  "tags": ['
INDEX_STORES = 1000
MATCH_EVERY = 10
PAGE_SIZE = 100


class SimulatedAccount(HttpApi):
    """Retain production request and credential scoping without a real saved login."""

    def _saved_token(self) -> str:
        return "benchmark-account"


def run(cold_rounds: int, warm_rounds: int, delay_ms: float) -> dict:
    """Check ordered results, links and evidence outside the measured RPC interval."""
    expected = [f"csp+https://github.com/bench/store{number:04}" for number in range(0, INDEX_STORES, MATCH_EVERY)]
    urls = [uri.removeprefix("csp+") for uri in expected]
    base_items = [
        {
            "path": ".csp_store/csp_store.json",
            "repository": {"full_name": url.removeprefix("https://github.com/"), "html_url": url},
        }
        for url in urls
    ]
    enriched_items = [
        {
            **item,
            "text_matches": [
                {
                    "property": "content",
                    "fragment": FRAGMENT,
                    "matches": [
                        {"text": "API", "indices": [FRAGMENT.index("API"), FRAGMENT.index("API") + len("API")]}
                    ],
                }
            ],
        }
        for item in base_items
    ]
    traffic = {"api_calls": 0, "api_response_json_bytes": 0}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/search/code" or request.url.params["page"] != "1":
            raise ValueError("unexpected backend request")
        time.sleep(delay_ms / 1000)
        items = enriched_items if request.headers["Accept"] == "application/vnd.github.text-match+json" else base_items
        response = httpx.Response(200, json={"items": items, "total_count": len(items), "incomplete_results": False})
        traffic["api_calls"] += 1
        traffic["api_response_json_bytes"] += len(response.content)
        return response

    def measure(dispatcher: Dispatcher) -> dict:
        traffic.update(api_calls=0, api_response_json_bytes=0)
        raw = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "stores/search",
                "params": {
                    "query": {"text": "API resilience"},
                    "store_uri_prefix": "csp+https://github.com/bench/",
                    "limit": PAGE_SIZE,
                },
            }
        ).encode()
        started_wall, started_cpu = time.perf_counter_ns(), time.process_time_ns()
        result = dispatch_line(dispatcher, raw)
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        cpu_ms = (time.process_time_ns() - started_cpu) / 1_000_000
        wall_ms = (time.perf_counter_ns() - started_wall) / 1_000_000
        if not isinstance(result, dict) or "error" in result:
            raise ValueError(f"RPC failed: {result}")
        body = result["result"]
        if "store_uris" in body:
            uris, matches = body["store_uris"], []
        else:
            uris = [hit["store"]["uri"] for hit in body["hits"]]
            assert [hit["store"]["browser_url"] for hit in body["hits"]] == urls
            matches = [hit["match"] for hit in body["hits"]]
            assert all(match == {"field": "description", "text": SENTENCE} for match in matches)
        assert uris == expected
        return {
            "wall_ms": wall_ms,
            "process_cpu_ms": cpu_ms,
            **traffic,
            "rpc_response_bytes": len(encoded),
            "results": len(uris),
            "matches": len(matches),
            "errors": 0,
            "uri_output_sha256": hashlib.sha256(json.dumps(uris).encode()).hexdigest(),
        }

    samples: dict[str, list[dict]] = {"cold": [], "warm": []}
    with TemporaryDirectory() as directory, httpx.Client(transport=httpx.MockTransport(handle)) as client:
        api = SimulatedAccount("github.com", "gh", {}, client)
        for number in range(cold_rounds):
            with BackendFactory() as factory:
                with patch("csp_backend_github.factory.time.monotonic", new=lambda: 1.0):
                    backend = factory.github(apis={"github.com": api}, cache_dir=Path(directory) / str(number))
                dispatcher = Dispatcher(backend)
                samples["cold"].append(measure(dispatcher))
                if number == cold_rounds - 1:
                    samples["warm"] = [measure(dispatcher) for _ in range(warm_rounds)]
    return {
        "indexed_stores": INDEX_STORES,
        "matching_stores": len(expected),
        "delay_ms": delay_ms,
        "cache": "unique empty cold caches; warm query primed; fixed candidate-cache clock",
        "transport": "production HttpApi and JSON decoding; simulated native index; fixed simulated account",
        "median": {
            state: {
                key: statistics.median(sample[key] for sample in values)
                for key in values[0]
                if key != "uri_output_sha256"
            }
            for state, values in samples.items()
        },
        "samples": samples,
    }


def main() -> None:
    """Emit raw samples and environment details for revision comparisons."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--cold-rounds", type=int, default=9)
    parser.add_argument("--warm-rounds", type=int, default=300)
    parser.add_argument("--delay-ms", type=float, default=10)
    args = parser.parse_args()
    if min(args.cold_rounds, args.warm_rounds) < 1 or args.delay_ms < 0:
        parser.error("round counts must be positive and delay must be nonnegative")
    result = {
        "revision": args.revision,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sdk_source": str(Path(csp_sdk.__file__).resolve()),
        **run(args.cold_rounds, args.warm_rounds, args.delay_ms),
    }
    sys.stdout.write(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
