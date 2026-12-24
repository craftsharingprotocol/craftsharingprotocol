"""csp craft search -- search configured sources through registered RPC servers."""

from __future__ import annotations

from typing import Literal

import typer

from csp.commands.output import MODE, RICH_MARKUP, apply_global_overrides, emit_error, get_mode
from csp.commands.renderers import render
from csp.ops.federated_search import federated_search
from csp.workflow.search import prepare_search
from csp.workspace import get_workspace

NO_MATCHES = 1
SEARCH_FAILED = 2

app = typer.Typer(
    rich_markup_mode=RICH_MARKUP,
    context_settings={"allow_interspersed_args": True},
    epilog=(
        "\b\nExamples\n"
        "  csp craft search 'retry timeout'\n"
        "  csp craft search '\"retry timeout\"'\n"
        '  csp craft search --craft-id "$CRAFT_ID"\n'
        "  csp craft search --include-content retry"
    ),
)


@app.callback(invoke_without_command=True)
def search_cmd(
    ctx: typer.Context,
    pattern: str | None = typer.Argument(None, help="Match any whitespace-separated keyword; omit to browse metadata"),
    store: list[str] = typer.Option(
        [],
        "--store",
        help="Search this store URI or known alias instead of configured sources (repeatable)",
    ),
    include_content: bool = typer.Option(
        False, "--include-content", help="Search revision content as well as metadata"
    ),
    craft_id: str | None = typer.Option(None, "--craft-id", help="Match a complete Craft ID exactly"),
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    """Search crafts in your configured sources.

    PATTERN matches any whitespace-separated keyword in metadata by default.
    Surround the complete query with double quotes to match one phrase.
    Preserve those quotes in the shell with single quotes: '"retry timeout"'.
    Search operators are plain text.
    Omit PATTERN to browse metadata. Use --craft-id to match a complete Craft ID
    and compare the default revision across matching stores.
    Add sources with csp store sources add. Both trusted and untrusted sources
    are searched. With no sources, no backend is queried. Use --include-content
    to search revision files too, or repeat --store URI_OR_ALIAS for a one-off search
    instead of your sources. Name the draft store to search it. Local craft and
    revision declines apply in both cases. Backend errors and result_limit
    warnings remain visible. Return at most 100 results ranked across all sources.
    An empty browse succeeds. A text or ID search with no matches exits 1.
    With no hits to return, a failed or incomplete search exits 2.
    """
    apply_global_overrides(ctx, output, debug)
    if ctx.invoked_subcommand:
        return

    if craft_id is not None:
        from csp_sdk.model.errors import InvalidDataError
        from csp_sdk.model.identity import craft_id as validate_craft_id

        try:
            validate_craft_id(craft_id)
        except InvalidDataError as exc:
            raise typer.BadParameter("expected a complete Craft ID", param_hint="--craft-id") from exc

    text = pattern
    match: Literal["keywords", "phrase"] = "keywords"
    if pattern is not None:
        from csp_sdk.backend.search import SearchQuery
        from csp_sdk.errors import InvalidParameterError

        text = pattern
        stripped = pattern.strip()
        if len(stripped) >= 2 and stripped.startswith('"') and stripped.endswith('"'):
            text, match = stripped[1:-1], "phrase"
        try:
            if "\r" in pattern or "\n" in pattern:
                raise InvalidParameterError("query must be a single line")
            SearchQuery(text, match=match)
        except InvalidParameterError as exc:
            raise typer.BadParameter("expected a nonempty, bounded single-line query", param_hint="PATTERN") from exc

    from csp_sdk.model.errors import CspError

    try:
        inputs = prepare_search(get_workspace(ctx), store)
    except (CspError, RuntimeError, ValueError) as exc:
        emit_error(ctx, exc)
        raise typer.Exit(SEARCH_FAILED) from exc
    if not inputs.servers:
        emit_error(ctx, "No backend servers configured. Run: csp servers add github")
        raise typer.Exit(SEARCH_FAILED)
    report = federated_search(
        inputs.servers,
        text,
        store_uris=inputs.store_uris,
        craft_id=craft_id,
        include_content=include_content,
        match=match,
        declined=inputs.declined,
        store_users=inputs.store_users,
    )
    report.pattern = pattern
    render(report, get_mode(ctx))
    if report.hits:
        return
    if report.errors or report.skipped:
        raise typer.Exit(SEARCH_FAILED)
    if pattern is not None or craft_id is not None:
        raise typer.Exit(NO_MATCHES)
