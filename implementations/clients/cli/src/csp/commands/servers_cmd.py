"""Inspect and create trusted local backend registrations."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import typer

from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    store_uri: str | None = typer.Option(None, "--store-uri", help="List backends that serve this StoreUri"),
) -> None:
    """List configured backend names and schemes without starting them."""
    import yaml
    from csp_sdk.model.errors import CspError
    from csp_sdk.model.identity import StoreUri

    from csp.ops.backend_connection import serves_store

    try:
        servers = get_workspace(ctx).rpc_servers()
        store = StoreUri(store_uri) if store_uri is not None else None
        entries = [
            {"name": name, "schemes": list(entry.schemes)}
            for name, entry in servers.items()
            if store is None or serves_store(name, entry, store)
        ]
    except (CspError, OSError, ValueError, yaml.YAMLError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc
    if get_mode(ctx) == JSON:
        emit_json(ctx, {"servers": entries})
    elif entries:
        for entry in entries:
            typer.echo(f"{entry['name']}\t{', '.join(entry['schemes'])}")
    else:
        typer.echo("No configured backends match." if store is not None else "No backend servers configured.")


@app.command("add")
def add_cmd(
    ctx: typer.Context,
    backend: str = typer.Argument(..., help="Installed backend preset: github or file"),
    host: list[str] = typer.Option(
        None, "--host", help="GitHub host to register (repeatable). Defaults to github.com when omitted."
    ),
    root: list[Path] = typer.Option(
        None, "--root", help="File backend directory to trust (required for file; repeatable)."
    ),
    user_uri: str | None = typer.Option(
        None, "--user-uri", help="File backend identity used for writes. Omit for read-only access."
    ),
) -> None:
    """Check backend RPC startup and add its registration to servers.yml."""
    if backend not in {"github", "file"}:
        raise typer.BadParameter("supported backend presets: github, file", param_hint="BACKEND")
    if backend == "file":
        if host:
            raise typer.BadParameter("--host is only supported for github", param_hint="--host")
        if not root:
            raise typer.BadParameter("file requires at least one --root directory", param_hint="--root")
    elif root or user_uri:
        raise typer.BadParameter("--root and --user-uri are only supported for file", param_hint="BACKEND")

    from csp_sdk.client.stdio import open_stdio
    from csp_sdk.model.errors import CspError

    from csp.formats.servers import StdioServerDef
    from csp.ops.executables import resolve_executable, search_places

    provider = get_workspace(ctx).servers_fs_provider()
    try:
        provider.load()
        if backend == "github":
            from csp_backend_github.factory import BackendFactory

            registration = BackendFactory.github_stdio(hosts=tuple(host)) if host else BackendFactory.github_stdio()
        else:
            from csp_backend_file.factory import BackendFactory as FileBackendFactory

            registration = FileBackendFactory.file_stdio(roots=tuple(root), user_uri=user_uri)
        registration = dataclasses.replace(registration, command=resolve_executable(registration.command))
        entry = StdioServerDef(
            command=list(registration.command),
            uri_prefixes=sorted({str(value).removesuffix("/") + "/" for value in registration.addressing.scope}),
        )
        with open_stdio(registration):
            pass
        created = provider.add(backend, entry)
    except (CspError, OSError, ValueError, RuntimeError) as exc:
        emit_error(ctx, exc)
        if isinstance(exc.__cause__, FileNotFoundError):
            typer.echo(
                f"Install csp-backend-{backend}: its executable was not found {search_places()}.",
                err=True,
            )
        raise typer.Exit(1) from exc

    next_command = 'csp craft search "your query"'
    if get_mode(ctx) == JSON:
        emit_json(
            ctx, {"server": backend, "path": str(provider.path), "created": created, "next_command": next_command}
        )
    else:
        action = "Added" if created else "Already configured"
        typer.echo(f"{action}: {backend} in {provider.path}")
        typer.echo(f"Next: {next_command}")


@app.command("remove")
def remove_cmd(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Registered backend name, as shown by csp servers list"),
    force: bool = typer.Option(False, "--force", help="Remove even if active stores would lose their backend"),
) -> None:
    """Delete a backend registration from servers.yml. The backend and its stores are not touched."""
    import yaml
    from csp_sdk.model.errors import CspError

    from csp.workflow.server_configuration import remove_server

    ws = get_workspace(ctx)
    try:
        provider = ws.servers_fs_provider()
        with ws.mutate_stores() as stores:
            remove_server(provider, name, stores.registrations, is_draft_store=ws.is_draft_store, force=force)
    except (CspError, OSError, ValueError, yaml.YAMLError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc
    if get_mode(ctx) == JSON:
        emit_json(ctx, {"server": name, "path": str(provider.path), "removed": True})
    else:
        typer.echo(f"Removed: {name} from {provider.path}")
