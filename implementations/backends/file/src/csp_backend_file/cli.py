"""Composition root for the locally registered filesystem stdio backend."""

import argparse
import sys
from pathlib import Path

from csp_sdk.backend import DEFAULT_FILE_LINK_MIN_SIZE
from csp_sdk.model.errors import CspError
from csp_sdk.server import serve_stdio

from csp_backend_file.factory import BackendFactory


def main(argv: list[str] | None = None) -> int:
    """Start the backend with protocol output isolated from diagnostics."""
    parser = argparse.ArgumentParser(description="Serve local CSP stores over JSON-RPC stdio.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run a locally registered backend process.")
    serve.add_argument("--stdio", action="store_true", required=True)
    serve.add_argument(
        "--root", type=Path, action="append", required=True, help="Directory to search recursively for stores."
    )
    serve.add_argument(
        "--user-uri",
        action="append",
        help="UserUri for writes. Omit for read-only access.",
    )
    serve.add_argument(
        "--file-link-min-size",
        type=int,
        default=DEFAULT_FILE_LINK_MIN_SIZE,
        help="Size at which file URLs are preferred, in MiB (default: 1).",
    )
    args = parser.parse_args(argv)
    if args.user_uri is not None and len(args.user_uri) != 1:
        serve.error("configure one --user-uri per file backend process")
    try:
        backend = BackendFactory(file_link_min_size=args.file_link_min_size).file(
            roots=tuple(args.root), user_uri=args.user_uri[0] if args.user_uri else None
        )
    except (OSError, ValueError, CspError) as exc:
        sys.stderr.write(f"Backend startup failed: {exc}\n")
        return 1
    serve_stdio(backend)
    return 0
