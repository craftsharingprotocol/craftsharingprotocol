"""Compose the local HTTP server and its stdio backend."""

import argparse
import secrets
from http.server import ThreadingHTTPServer
from pathlib import Path

from csp_sdk.backend import UriPrefixAddressing
from csp_sdk.client import StdioRegistration
from csp_sdk.client.downloads import FileDownloader, download_origin
from csp_sdk.client.stdio import RpcRetrieval
from csp_sdk.client.transport import StdioSession
from csp_sdk.errors import OperationError, describe
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri

from csp_inspector.discovery import discover
from csp_inspector.downloads import InspectorDownload
from csp_inspector.examples import ExampleProvider, load_named_examples
from csp_inspector.server import handler_for


def example_craft(value: str) -> CraftUri:
    """Parse a CraftUri argument so a malformed value is a usage error."""
    try:
        return CraftUri.parse(value)
    except CspError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect a locally registered CSP stdio backend.")
    parser.add_argument(
        "--uri-prefix",
        action="append",
        required=True,
        help="Trusted CSP URI prefix ending in /; repeat for multiple locations",
    )
    parser.add_argument("--port", type=int, default=8765, help="Loopback HTTP port (default: 8765)")
    parser.add_argument("--example-craft", type=example_craft, help="Craft to fetch for live request examples")
    parser.add_argument("--examples", type=Path, help="Local JSON file with named request examples")
    parser.add_argument(
        "--download-origin",
        action="append",
        type=download_origin,
        default=[],
        help="Trusted HTTPS origin for file downloads; repeat for multiple origins (default: none)",
    )
    parser.add_argument(
        "--download-root", type=Path, action="append", default=[], help="Trusted local directory for file URL downloads"
    )
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Backend argv after --")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    if not command:
        parser.error("backend command required after --")
    try:
        addressing = UriPrefixAddressing(*args.uri_prefix)
        if args.example_craft:
            if args.example_craft.digest:
                parser.error("--example-craft must be unpinned")
            addressing.validate_store(args.example_craft.store)
    except (CspError, OperationError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    try:
        named_examples = load_named_examples(args.examples) if args.examples else {}
    except (CspError, OSError, ValueError) as exc:
        parser.error(f"--examples: {exc}")
    try:
        session = StdioSession(StdioRegistration(addressing=addressing, command=tuple(command)))
    except OperationError as exc:
        parser.exit(1, f"csp-inspector: {describe(exc)}\n")
    try:
        try:
            discovery, discovery_document = discover(session)
            download = InspectorDownload(
                FileDownloader(tuple(args.download_origin), roots=tuple(args.download_root))
                if args.download_origin or args.download_root
                else None
            )
            examples = ExampleProvider(
                session,
                discovery.methods,
                RpcRetrieval(session, download=download.callback).fetch,
                args.example_craft,
            )
            if args.example_craft:
                try:
                    examples.get(refresh=True)
                except OperationError as exc:
                    parser.exit(1, f"csp-inspector: --example-craft {args.example_craft}: {describe(exc)}\n")
                except CspError as exc:
                    parser.exit(1, f"csp-inspector: --example-craft {args.example_craft}: {exc}\n")
            handler = handler_for(
                session,
                discovery,
                secrets.token_urlsafe(32),
                examples,
                discovery_document=discovery_document,
                download=download,
                named_examples=named_examples,
            )
            server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
        except OperationError as exc:
            parser.exit(1, f"csp-inspector: {describe(exc)}\n")
        except (CspError, OSError) as exc:
            parser.exit(1, f"csp-inspector: {exc}\n")
        with server:
            print(f"CSP Inspector: http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
