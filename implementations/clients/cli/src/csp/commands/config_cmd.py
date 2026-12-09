"""csp config -- inspect settings."""

from __future__ import annotations

import typer
from csp_sdk.errors import OperationError
from csp_sdk.model import CspError

from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workflow.config import reset_value, set_value
from csp.workspace import get_workspace

app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


def _warn_if_config_unparseable(ws: object) -> None:
    """Warn on stderr when config.yml exists but does not parse.

    `config get` is the one command every skill and hook runs, and today it
    answers from schema defaults when the file is invalid, presenting them as
    though they were the user's settings. Warning here is what makes the failure
    discoverable at all; `csp status` reports the same condition as a health row.

    stderr, not stdout: callers parse stdout as the resolved environment (the
    skills' `<csp_env>` block, `session_start.sh`), so a warning on stdout would
    corrupt it. Never raises and never changes the exit code, for the same
    reason -- an invalid config still resolves to a usable default environment,
    and failing here would break every skill entry instead of only warning.
    """
    try:
        provider = ws.config_fs_provider()  # type: ignore[attr-defined]
        error = provider.load_error()
    except Exception:  # noqa: BLE001 - a diagnostic must not break the command it annotates
        return
    if not error:
        return
    typer.echo(f"WARNING: {provider.path} could not be read: {error}", err=True)
    typer.echo(
        "         Reporting schema defaults instead. Every feature setting in that file is "
        "ignored and anonymous telemetry stays off until it parses.",
        err=True,
    )
    typer.echo(
        "         `csp config set` will refuse to run until then, so fix the key by hand. See `csp status`.",
        err=True,
    )


@app.command("get")
def config_get(
    ctx: typer.Context,
    key: str | None = typer.Argument(None, help="Dotted key to resolve (e.g. plugin.root). Omit for all."),
) -> None:
    """Resolve CSP environment. Omit KEY for the full environment."""
    ws = get_workspace(ctx)
    mode = get_mode(ctx)
    _warn_if_config_unparseable(ws)

    if key is not None:
        # Single key lookup — always plain text regardless of --output
        value = ws.config.key(key)
        if value is None:
            emit_error(ctx, f"unknown key {key!r}")
            raise typer.Exit(2)

        typer.echo(value)
        return

    # Full environment
    env = ws.config.env()

    if mode == JSON:
        emit_json(ctx, env)
    else:
        _print_flat(env)


@app.command("set")
def config_set(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Declared config key, e.g. plugin.craft_hint.enabled"),
    value: str | None = typer.Argument(None, help="Value to validate and persist, e.g. false"),
    file: typer.FileText | None = typer.Option(
        None, "--file", encoding="utf-8", help="Read the value from a UTF-8 file"
    ),
) -> None:
    """Set one declared local configuration value."""

    if (value is None) == (file is None):
        raise typer.BadParameter("provide either VALUE or --file, exclusively")
    try:
        text = file.read() if file is not None else value
        assert text is not None
        ws = get_workspace(ctx)
        result = set_value(ws, key, text)
    except (CspError, OSError, ValueError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(2)

    typer.echo(f"Set {key} = {result}")


@app.command("reset")
def config_reset(
    ctx: typer.Context,
    key: str = typer.Argument(..., help="Declared config key to restore to its fallback value"),
) -> None:
    """Remove a personal value and restore its fallback."""
    try:
        ws = get_workspace(ctx)
        result = reset_value(ws, key)
    except (CspError, OSError, ValueError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(2)
    typer.echo(f"Reset {key} = {result}")


def _print_flat(node: object, prefix: str = "") -> None:
    """Print env as flat dotted key: value lines."""
    if isinstance(node, dict):
        for k, v in node.items():
            _print_flat(v, f"{prefix}.{k}" if prefix else k)
    else:
        typer.echo(f"{prefix}: {node}")


@app.command("set-user-id")
def config_set_user_id(
    ctx: typer.Context,
    user_id: str = typer.Argument(
        ...,
        help="Identity as host/username, e.g. github.com/alice",
    ),
    remove: bool = typer.Option(
        False, "--remove", "-r", help="Remove the identity for this identity's host instead of setting it"
    ),
) -> None:
    """Set (or remove) the network discovery identity for a host in ~/.csp/vault/config/config.yml.

    CSP uses these host identities for network discovery. For store operations,
    set user_uri in servers.yml or stores.yml. Setting a discovery identity
    checks the current gh login and warns on a mismatch.
    """

    ws = get_workspace(ctx)
    try:
        uri, warning = ws.identity.set(user_id, remove=remove)
    except (CspError, ValueError) as exc:
        emit_error(ctx, f"invalid identity {user_id!r}: {exc}")
        raise typer.Exit(2)

    if remove:
        if warning:
            typer.echo(f"WARNING: {warning}", err=True)
        typer.echo(f"Removed identity for {uri.host}")
        return
    if warning:
        typer.echo(f"WARNING: {warning}", err=True)
    typer.echo(f"Set identity for {uri.host}: {uri}")


@app.command("whoami")
def config_whoami(
    ctx: typer.Context,
    host: str | None = typer.Option(
        None,
        "--host",
        help="Resolve just this host's identity (e.g. github.com) instead of listing every "
        "identity CSP knows about. Use this in scripts that need one specific host's login.",
    ),
    refresh: bool = typer.Option(
        False,
        "--refresh",
        help="Bypass the 24h identity cache and re-fetch via `gh api user` (e.g. after switching gh accounts).",
    ),
) -> None:
    """List every identity CSP knows about, or resolve just one with --host.

    With no options, lists every host -> identity pair CSP knows about:
    config.yml's persistent `user_ids` map, plus the identity CSP would
    auto-resolve for the default host (via the identity cache or `gh api
    user`) if that host isn't already pinned there. Identities aren't limited
    to GitHub -- a host can be on GitHub, PyPI, or any other identity provider.
    Also lists any other host `gh` is authenticated against (from `gh`'s own
    multi-account config) that CSP hasn't recorded, marked "not added" with
    the `csp config set-user-id` command to pin it.

    Pass `--host` to resolve and print just one host's identity instead.
    Network identity resolution uses --user-uri / CSP_USER_URI, then the per-host
    map in config.yml, then the identity cache, then `gh api user`.
    `csp status` reads this same cache, so a
    `--refresh` here also freshens what they report.
    """

    ws = get_workspace(ctx)
    mode = get_mode(ctx)

    try:
        if host is not None:
            uri = ws.identity.resolve(host=host, refresh=refresh)
            if mode == JSON:
                emit_json(ctx, {"user_id": str(uri), "host": uri.host})
            else:
                typer.echo(str(uri))
            return
        identities = ws.identity.all(refresh=refresh)
        available = {h: uri for h, uri in ws.identity.discoverable().items() if h not in identities}
    except (OperationError, OSError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc

    if mode == JSON:
        emit_json(
            ctx,
            {
                "identities": {h: str(uri) for h, uri in identities.items()},
                "available": {h: str(uri) for h, uri in available.items()},
            },
        )
    elif not identities and not available:
        typer.echo("No identities found. Run `gh auth login` or `csp config set-user-id <user-uri>`.")
    else:
        for h, uri in identities.items():
            typer.echo(f"{h}: {uri}")
        for h, uri in available.items():
            typer.echo(f"{h}: {uri}  (not added -- run `csp config set-user-id {uri}`)")
