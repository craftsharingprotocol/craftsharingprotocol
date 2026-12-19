"""Local store configuration and remote backend operations."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum

import typer
from csp_sdk.backend import StoreAudience
from csp_sdk.client import Client
from csp_sdk.errors import MissingRequiredMethodError
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from csp_sdk.rpc.wire import encode_resolve, encode_store_create, encode_store_search, encode_store_update

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json
from csp.commands.store_configuration_cmd import StoreGroup, register
from csp.ops.backend_connection import serves_store
from csp.ops.results import mutation_attempt
from csp.text import discovery_store_search
from csp.workflow.store_backend import search_stores
from csp.workspace import get_workspace
from csp.workspace.backend_connection import connect_backends, select_servers
from csp.workspace.store_registry import resolve_store_uri

app = typer.Typer(cls=StoreGroup, rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


class Scope(str, Enum):
    personal = "personal"
    shared = "shared"
    organization = "organization"
    public = "public"


@app.callback()
def _global(
    ctx: typer.Context,
    server: str | None = typer.Option(
        None, "--server", help="Select a configured backend; otherwise route by URI or search all backends"
    ),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)
    ctx.ensure_object(dict)
    ctx.obj["stores_server"] = server


@contextmanager
def _client(ctx: typer.Context, store: StoreUri | None = None) -> Iterator[Client]:
    ws = get_workspace(ctx)
    name = ctx.obj["stores_server"]
    try:
        with connect_backends(ws, store=store, server=name) as client:
            yield client
    except (CspError, OSError, ValueError, RuntimeError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc


register(app, _client)


def _store(ctx: typer.Context, value: str) -> StoreUri:
    try:
        return resolve_store_uri(value, get_workspace(ctx).vault.stores_fs_provider().registrations())
    except (CspError, OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc), param_hint="STORE_URI") from exc


def _check_file_writer(ctx: typer.Context, store: StoreUri) -> None:
    """Raise ``ValueError`` with the fix when a file backend registered without ``--user-uri`` serves *store*."""
    ws = get_workspace(ctx)
    if ws.is_draft_store(store):
        return
    for name, entry in select_servers(ws, store=store, server=ctx.obj["stores_server"]).items():
        if entry.is_file and entry.command_account() is None and serves_store(name, entry, store):
            raise ValueError(
                f"server {name!r} is registered read-only, so it cannot create stores. "
                f"Run `csp servers remove {name}`, then `csp servers add file` again with every --root "
                "and `--user-uri <host/username>`."
            )


@app.command("search")
def search_cmd(
    ctx: typer.Context,
    query: str | None = typer.Argument(None, help="Search store metadata; omit to browse"),
    store_uri_prefix: str | None = typer.Option(
        None, "--store-uri-prefix", help="Restrict candidate StoreUris by prefix"
    ),
    limit: int = typer.Option(100, "--limit", min=1, max=1000, help="Maximum candidates per backend"),
) -> None:
    """Search store metadata or browse candidate StoreUris."""
    try:
        stores = search_stores(
            get_workspace(ctx), query, store_uri_prefix=store_uri_prefix, limit=limit, server=ctx.obj["stores_server"]
        )
        emit_json(ctx, discovery_store_search(encode_store_search(stores)))
    except (CspError, OSError, ValueError, RuntimeError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc


@app.command("resolve")
def resolve_cmd(
    ctx: typer.Context,
    store_uri: str = typer.Argument(
        ..., help="Store URI or known alias, e.g. csp+https://github.com/alice/crafts or team"
    ),
) -> None:
    """Read metadata, audience scope. Save this JSON for update --expected."""
    store = _store(ctx, store_uri)
    with _client(ctx, store) as client:
        if client.store_resolver is None:
            raise MissingRequiredMethodError("server does not advertise stores/resolve")
        emit_json(ctx, encode_resolve(client.store_resolver.resolve(store), include_document_version=True))


@app.command("create")
def create_cmd(
    ctx: typer.Context,
    store_uri: str = typer.Argument(..., help="Store URI or known alias for the new store"),
    metadata: typer.FileBinaryRead = typer.Option(..., "--metadata", help="Canonical csp_store.json file"),
    audience_scope: Scope = typer.Option(Scope.personal, "--audience-scope", help="Requested store audience scope"),
) -> None:
    """Create an empty store and return its URI, metadata digest, and audience."""
    store = _store(ctx, store_uri)
    with _client(ctx, store) as client:
        if client.store_creator is None:
            _check_file_writer(ctx, store)
            raise MissingRequiredMethodError("server does not advertise stores/create")
        requested = StoreAudience.model_validate({"scope": audience_scope.value})
        with mutation_attempt(str(store)):
            created = client.store_creator.create(store, metadata.read(), requested)
        emit_json(ctx, encode_store_create(created))


@app.command("update")
def update_cmd(
    ctx: typer.Context,
    store_uri: str = typer.Argument(..., help="Store URI or known alias to update"),
    metadata: typer.FileBinaryRead = typer.Option(..., "--metadata", help="Replacement csp_store.json file"),
    expected: typer.FileText = typer.Option(
        ..., "--expected", help="Saved store resolve, create, or update JSON output"
    ),
) -> None:
    """Replace metadata if the current digest matches the reviewed digest."""
    store = _store(ctx, store_uri)
    with _client(ctx, store) as client:
        if client.store_updater is None:
            raise MissingRequiredMethodError("server does not advertise stores/update")
        reviewed = json.load(expected)
        digest = None
        if isinstance(reviewed, dict):
            acknowledgment = reviewed.get("store")
            digest = (
                acknowledgment.get("metadata_digest")
                if isinstance(acknowledgment, dict)
                else reviewed.get("store_metadata_digest")
            )
        if not isinstance(digest, str):
            raise ValueError("--expected requires a store metadata digest. Run csp store resolve again.")
        with mutation_attempt(str(store)):
            committed = client.store_updater.update(store, metadata.read(), digest)
        emit_json(ctx, encode_store_update(committed))
