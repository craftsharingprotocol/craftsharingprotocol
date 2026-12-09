"""Composition root for a locally registered GitHub stdio backend."""

import argparse
import os
import sys
from pathlib import Path

from csp_sdk.backend import DEFAULT_FILE_LINK_MIN_SIZE
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import UserUri
from csp_sdk.server import serve_stdio

from csp_backend_github.cache import MAX_CACHE_BYTES, MAX_CACHE_ENTRIES, MAX_CACHE_ENTRY_BYTES, default_cache_dir
from csp_backend_github.factory import BackendFactory
from csp_backend_github.filesystem_snapshots import FilesystemSnapshots


def _cache_limit(args: argparse.Namespace, name: str, default: int) -> int:
    selected = getattr(args, name, None)
    return selected if selected is not None else int(os.environ.get("CSP_GITHUB_" + name.upper(), default))


def main(argv: list[str] | None = None) -> int:
    """Start the registered backend with protocol output isolated from diagnostics."""
    parser = argparse.ArgumentParser(description="Serve the CSP GitHub backend over JSON-RPC stdio.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a locally registered backend process.")
    serve.add_argument("--stdio", action="store_true", required=True, help="Use newline-delimited JSON-RPC.")
    serve.add_argument(
        "--host", action="append", help="Trusted GitHub host. Repeat for several hosts. Defaults to github.com."
    )
    serve.add_argument("--user-uri", help="Use this saved GitHub account (host/username).")
    serve.add_argument("--cache-dir", type=Path, help="Directory for private, persistent Git object cache.")
    cache = serve.add_mutually_exclusive_group()
    cache.add_argument("--cache-enabled", dest="cache_enabled", action="store_true", default=None)
    cache.add_argument("--no-cache-enabled", dest="cache_enabled", action="store_false")
    serve.add_argument("--cache-max-bytes", type=int, help="Retention bytes per cache tier (positive integer).")
    serve.add_argument("--cache-max-entries", type=int, help="Retained objects per cache tier (positive integer).")
    serve.add_argument(
        "--cache-max-entry-bytes", type=int, help="Maximum retained disk object bytes (positive integer)."
    )
    reset = commands.add_parser("cache-clear", help="Clear the local cache before restarting the backend.")
    reset.add_argument("--cache-dir", type=Path, help="Cache directory to clear.")
    serve.add_argument(
        "--file-link-min-size",
        type=int,
        default=DEFAULT_FILE_LINK_MIN_SIZE,
        help="Size at which download links are preferred, in MiB (positive integer; default: 1).",
    )
    args = parser.parse_args(argv)
    factory: BackendFactory | None = None
    try:
        directory = args.cache_dir or (Path(value) if (value := os.environ.get("CSP_GITHUB_CACHE_DIR")) else None)
        if args.command == "cache-clear":
            FilesystemSnapshots(directory or default_cache_dir()).clear()
            return 0
        factory = BackendFactory(
            file_link_min_size=getattr(args, "file_link_min_size", DEFAULT_FILE_LINK_MIN_SIZE),
            cache_max_bytes=_cache_limit(args, "cache_max_bytes", MAX_CACHE_BYTES),
            cache_max_entries=_cache_limit(args, "cache_max_entries", MAX_CACHE_ENTRIES),
            cache_max_entry_bytes=_cache_limit(args, "cache_max_entry_bytes", MAX_CACHE_ENTRY_BYTES),
        )
        enabled = args.cache_enabled
        if enabled is None:
            setting = os.environ.get("CSP_GITHUB_CACHE", "1").lower()
            if setting not in {"0", "1"}:
                raise ValueError("CSP_GITHUB_CACHE must be 0 or 1")
            enabled = setting == "1"
        backend = factory.github(
            bind_account=True,
            hosts=tuple(args.host or ("github.com",)),
            cache_dir=directory,
            cache_enabled=enabled,
            user_uri=UserUri(args.user_uri) if args.user_uri is not None else None,
        )
    except (CspError, RuntimeError, ValueError) as exc:
        if factory is not None:
            factory.close()
        sys.stderr.write(f"Backend startup failed: {exc}\n")
        return 1
    try:
        serve_stdio(backend)
    finally:
        factory.close()
    return 0
