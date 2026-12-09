"""Workspace-local known stores, sources, trust, and publishing destinations."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, replace
from typing import Any

import click
import typer
import yaml
from csp_sdk.client import Client
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import StoreUri
from typer.core import TyperGroup

from csp.commands.output import RICH_MARKUP, emit_error, emit_json
from csp.formats.store import StoreRegistration
from csp.workflow.store_configuration import ConnectStore, Membership, add_store, delete_store, find_store, remove_store
from csp.workspace import get_workspace
from csp.workspace.providers.stores_fs import StoresFileSystemProvider
from csp.workspace.store_registry import STORE_TARGET_HELP


class StoreGroup(TyperGroup):
    help_order = (
        "list",
        "sources",
        "destinations",
        "add",
        "trust",
        "untrust",
        "set-default",
        "remove",
        "search",
        "resolve",
        "create",
        "update",
    )

    def list_commands(self, ctx: click.Context) -> list[str]:
        commands = super().list_commands(ctx)
        return [name for name in self.help_order if name in commands] + [
            name for name in commands if name not in self.help_order
        ]


def _record(store: StoreRegistration) -> dict[str, Any]:
    record = {**asdict(store), "uri": str(store.uri)}
    if store.user_uri is None:
        del record["user_uri"]
    return record


def _require(
    provider: StoresFileSystemProvider, target: str, membership: Membership, connect: ConnectStore
) -> StoreRegistration:
    store = find_store(provider.registrations(), target, connect)
    if store is None or not getattr(store, membership):
        raise ValueError(f"Unknown {membership} store {target!r}")
    return store


def register(app: typer.Typer, client: Callable[[typer.Context, StoreUri], AbstractContextManager[Client]]) -> None:
    def execute(ctx: typer.Context, action: Callable[[StoresFileSystemProvider], Any]) -> None:
        ws = get_workspace(ctx)
        try:
            with ws.mutate_stores() as provider:
                result = action(provider)
            emit_json(ctx, _record(result) if isinstance(result, StoreRegistration) else result)
        except (CspError, OSError, ValueError, yaml.YAMLError) as exc:
            emit_error(ctx, exc)
            raise typer.Exit(1) from exc

    def add(
        ctx: typer.Context,
        provider: StoresFileSystemProvider,
        target: str,
        alias: str | None,
        membership: Membership | None,
        trusted: bool = False,
    ) -> StoreRegistration:
        return add_store(
            provider, target, membership, connect=lambda uri: client(ctx, uri), alias=alias, trusted=trusted
        )

    def install_list(group: typer.Typer, membership: Membership | None = None) -> None:
        @group.command("list")
        def list_stores(ctx: typer.Context) -> None:
            """List local registrations and their source, trust, and destination settings."""

            def action(provider: StoresFileSystemProvider) -> dict:
                stores = sorted(
                    provider.registrations(), key=lambda store: (store.alias or str(store.uri), str(store.uri))
                )
                return {
                    "stores": [_record(store) for store in stores if membership is None or getattr(store, membership)]
                }

            execute(ctx, action)

    def install(group: typer.Typer, membership: Membership) -> None:
        install_list(group, membership)

        @group.command(
            "remove",
            help=(
                "Remove a source and withdraw its trust."
                if membership == "source"
                else "Remove a publishing destination and clear its default selection."
            ),
        )
        def remove(ctx: typer.Context, target: str = typer.Argument(..., help=STORE_TARGET_HELP)) -> None:
            execute(
                ctx, lambda provider: remove_store(provider, target, membership, connect=lambda uri: client(ctx, uri))
            )

    install_list(app)
    sources = typer.Typer(cls=StoreGroup, rich_markup_mode=RICH_MARKUP, no_args_is_help=True)
    destinations = typer.Typer(cls=StoreGroup, rich_markup_mode=RICH_MARKUP, no_args_is_help=True)
    install(sources, "source")
    install(destinations, "destination")

    @destinations.command("add")
    def add_destination(
        ctx: typer.Context,
        target: str = typer.Argument(..., help=STORE_TARGET_HELP),
        alias: str | None = typer.Option(None, "--alias", help="Unique local store name"),
    ) -> None:
        """Resolve a store through the backend, then add it as a publishing destination."""
        execute(ctx, lambda provider: add(ctx, provider, target, alias, "destination"))

    @sources.command("add")
    def add_source(
        ctx: typer.Context,
        target: str = typer.Argument(..., help=STORE_TARGET_HELP),
        alias: str | None = typer.Option(None, "--alias", help="Unique local store name"),
        trusted: bool = typer.Option(
            False, "--trusted", help="Explicitly trust this source; content verification still applies"
        ),
    ) -> None:
        """Resolve a store through the backend, then add it as a source. Trust requires --trusted."""
        execute(ctx, lambda provider: add(ctx, provider, target, alias, "source", trusted))

    @sources.command("trust")
    def trust(ctx: typer.Context, target: str = typer.Argument(..., help="Source alias or StoreUri")) -> None:
        """Explicitly trust a configured source."""

        def action(provider: StoresFileSystemProvider) -> StoreRegistration:
            store = replace(_require(provider, target, "source", lambda uri: client(ctx, uri)), trusted=True)
            provider.configure(store)
            return store

        execute(ctx, action)

    @sources.command("untrust")
    def untrust(ctx: typer.Context, target: str = typer.Argument(..., help="Source alias or StoreUri")) -> None:
        """Withdraw trust while keeping the source configured."""

        def action(provider: StoresFileSystemProvider) -> StoreRegistration:
            store = replace(_require(provider, target, "source", lambda uri: client(ctx, uri)), trusted=False)
            provider.configure(store)
            return store

        execute(ctx, action)

    @destinations.command("set-default")
    def set_default(
        ctx: typer.Context, target: str = typer.Argument(..., help="Destination alias or StoreUri")
    ) -> None:
        """Select one default among the configured publishing destinations."""

        def action(provider: StoresFileSystemProvider) -> StoreRegistration:
            store = replace(
                _require(provider, target, "destination", lambda uri: client(ctx, uri)), default_destination=True
            )
            provider.configure(store)
            return store

        execute(ctx, action)

    @app.command("add")
    def add_entry(
        ctx: typer.Context,
        target: str = typer.Argument(..., help=STORE_TARGET_HELP),
        alias: str | None = typer.Option(None, "--alias", help="Unique local store name"),
    ) -> None:
        """Resolve a store and save its entry. A new entry has no memberships. An existing one keeps its settings."""
        execute(ctx, lambda provider: add(ctx, provider, target, alias, None))

    @app.command("remove")
    def remove_entry(
        ctx: typer.Context,
        target: str = typer.Argument(..., help=STORE_TARGET_HELP),
        force: bool = typer.Option(False, "--force", help="Delete even while the store is a source or destination"),
    ) -> None:
        """Delete a store's entry from stores.yml. The store itself is not deleted."""
        execute(ctx, lambda provider: delete_store(provider, target, connect=lambda uri: client(ctx, uri), force=force))

    app.add_typer(sources, name="sources", help="Manage sources and explicit trust")
    app.add_typer(destinations, name="destinations", help="Manage publishing destinations")
