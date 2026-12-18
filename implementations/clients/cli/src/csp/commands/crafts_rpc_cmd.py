"""Craft operations through the SDK and registered JSON-RPC backends."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

import typer
import yaml
from csp_sdk.backend import MutationResult
from csp_sdk.backend.listing import DEFAULT_LIST_LIMIT, MAX_LIST_LIMIT
from csp_sdk.errors import OperationError, describe
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri
from csp_sdk.model.index import CRAFT_INDEX_FILENAME
from csp_sdk.rpc.wire import project_deletion, project_mutation

from csp.commands._lazy import lazy_app, lazy_command, lazy_group
from csp.commands.output import JSON, MODE, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.commands.renderers import RemoteCraftShowResult, render
from csp.ops.verified_fetch import VerifiedFetchReport
from csp.workflow import publication
from csp.workflow.declines import set_declined
from csp.workspace import Workspace, get_workspace
from csp.workspace.declines import DeclineAction

if TYPE_CHECKING:
    from csp_sdk.client import FetchedCraft
    from csp_sdk.model.revision import CraftContent

app = typer.Typer(
    cls=lazy_group(
        {
            "search": lazy_app("search", "csp.commands.search_cmd", short_help="Search crafts"),
            "preferences": lazy_app(
                "preferences", "csp.commands.crafts_preferences_cmd", help="Set local preference values for a craft"
            ),
        },
        commands={
            "clean": lazy_command(
                "csp.commands.crafts_clean_cmd",
                "crafts_clean_cmd",
                name="clean",
                help="Stage a draft or store craft cleaned for one destination",
            ),
            "stage": lazy_command(
                "csp.commands.crafts_stage_cmd",
                "crafts_stage_cmd",
                name="stage",
                help="Stage an editable working copy of a published or draft revision",
            ),
            "audit": lazy_command(
                "csp.commands.crafts_audit_cmd",
                "crafts_audit_cmd",
                name="audit",
                help="Audit a local craft folder or a complete revision fetched through its CSP backend.",
            ),
        },
        help_order=(
            "search",
            "list",
            "show",
            "preferences",
            "candidates",
            "create",
            "stage",
            "clean",
            "audit",
            "publish",
            "update",
            "declines",
            "deprecate",
            "undeprecate",
            "delete",
            "revisions",
        ),
    ),
    rich_markup_mode=RICH_MARKUP,
    no_args_is_help=True,
)


@app.callback()
def _global(
    ctx: typer.Context,
    output: str = typer.Option(MODE, "--output", hidden=True, help="Output format: rich, plain, or json"),
    debug: bool = typer.Option(False, "--debug", hidden=True, help="Write debug logs"),
) -> None:
    apply_global_overrides(ctx, output, debug)


@contextmanager
def _errors(ctx: typer.Context, attempt: dict[str, str] | None = None) -> Iterator[None]:
    """Report failures and exit 1. A retryable failure also names *attempt*, the craft that may now exist."""
    try:
        yield
    except typer.Exit:
        raise
    except (CspError, OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        named = attempt if attempt and isinstance(exc, OperationError) and exc.retryable else None
        emit_error(ctx, exc, **({"attempt": named} if named else {}))
        if named and get_mode(ctx) != JSON:
            typer.echo(
                f"Inspect the attempted draft with `csp craft show {named['craft_uri']}`.",
                err=True,
            )
        raise typer.Exit(1) from exc


def _result(ctx: typer.Context, result: MutationResult, *, content: bool) -> None:
    emit_json(ctx, project_mutation(result, content=content))


candidates_app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)
app.add_typer(candidates_app, name="candidates", help="Author candidate crafts in a temporary folder")


@candidates_app.command("start")
def candidates_start_cmd(ctx: typer.Context) -> None:
    """Allocate a temporary folder to author candidate crafts in.

    Returns run and path. Write each candidate as path/<name>/CRAFT.md.
    `csp craft create` removes each candidate once its craft is created.
    Call `csp craft candidates finish` when you are done.
    A run nobody finishes is removed by the next `candidates start` after 4 hours.
    """
    from csp.workflow.candidates import start_candidates

    started = start_candidates(get_workspace(ctx))
    emit_json(ctx, {"run": started.run, "path": str(started.path)})


@candidates_app.command("finish")
def candidates_finish_cmd(
    ctx: typer.Context, run: str = typer.Argument(..., help="The run that `candidates start` returned")
) -> None:
    """Remove a candidates folder and everything left in it."""
    from csp.workflow.candidates import finish_candidates

    try:
        finish_candidates(get_workspace(ctx), run)
    except ValueError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(1) from exc
    emit_json(ctx, {"run": run, "finished": True})


declines_app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)
app.add_typer(declines_app, name="declines", help="Manage local search and publishing declines")


def _decline_action(search: bool, publish: bool, *, required: bool = True) -> DeclineAction | None:
    if search and publish or required and not (search or publish):
        raise typer.BadParameter("select exactly one of --search or --publish")
    return "search" if search else "publish" if publish else None


@declines_app.command("add")
def decline_add_cmd(
    ctx: typer.Context,
    target: str = typer.Argument(..., help="CraftId for all revisions, or full sha256: revision digest across stores"),
    search: bool = typer.Option(False, "--search", help="Exclude the craft or revision from search results"),
    publish: bool = typer.Option(False, "--publish", help="Block publishing the craft or revision across destinations"),
    reason: str | None = typer.Option(None, "--reason", help="Optional explanation (1-2048 characters)"),
) -> None:
    """Record one local decline, preserving its timestamp and existing reason unless supplied."""

    action = _decline_action(search, publish)
    assert action is not None
    with _errors(ctx):
        message = set_declined(get_workspace(ctx), target, declined=True, action=action, reason=reason)
        if get_mode(ctx) == JSON:
            emit_json(ctx, {"message": message})
        else:
            typer.echo(message)


@declines_app.command("remove")
def decline_remove_cmd(
    ctx: typer.Context,
    target: str = typer.Argument(..., help="CraftId or full sha256: revision digest matching the recorded decline"),
    search: bool = typer.Option(False, "--search", help="Remove a search decline"),
    publish: bool = typer.Option(False, "--publish", help="Remove a publishing decline"),
) -> None:
    """Remove one local decline. Other declines, trust, and audit requirements remain effective."""

    action = _decline_action(search, publish)
    assert action is not None
    with _errors(ctx):
        message = set_declined(get_workspace(ctx), target, declined=False, action=action)
        if get_mode(ctx) == JSON:
            emit_json(ctx, {"message": message})
        else:
            typer.echo(message)


@declines_app.command("list")
def decline_list_cmd(
    ctx: typer.Context,
    search: bool = typer.Option(False, "--search", help="List search declines"),
    publish: bool = typer.Option(False, "--publish", help="List publishing declines"),
) -> None:
    """List both kinds of local declines, with their target, timestamp, and optional reason."""
    import json

    action = _decline_action(search, publish, required=False)
    with _errors(ctx):
        records = get_workspace(ctx).vault.declines_fs_provider().list(action)
        if get_mode(ctx) == JSON:
            emit_json(ctx, {"declines": [asdict(record) for record in records]})
        else:
            for record in records:
                typer.echo(f"{record.action}\t{record.target}\t{record.at}\t{json.dumps(record.reason or '')}")
            if not records:
                typer.echo("No declines.")


@app.command("publish")
def publish_cmd(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="Directory containing CRAFT.md and optional supporting files"),
    approved_revision: str = typer.Option(..., "--approved-revision", help="Digest of the revision the user approved"),
    store: str | None = typer.Option(
        None, "--store", help="Destination URI or alias; defaults to the configured destination"
    ),
    source: str | None = typer.Option(None, "--source", help="Pinned source CraftUri for a copy or derivation"),
) -> None:
    """Publish a first revision from exact local files. Existing crafts require update.

    Content must already be cleaned and approved by the caller. Stores other than
    the draft store also require a cleared `csp craft audit` verdict for these exact bytes,
    recorded for the destination by auditing the working copy `csp craft clean` prepared for it.
    --approved-revision is the digest of the revision the user approved.
    A working copy staged by `csp craft clean <CraftUri>` publishes only to its selected stores,
    records the source it was copied from, and remains until every selected store succeeds.
    Call publish once per selected store. Completed and pending writes are recorded.
    Resolve sharing questions before publishing. Changed destination metadata or audience
    require fresh cleaning, audit and approval before a new write.
    Returns revision, index and index_digest in the JSON-RPC result.
    After a retryable failure, retry the identical command. If sharing conditions changed,
    the retry checks for the exact published revision without sending a write.
    """
    with _errors(ctx):
        result = publication.publish(
            get_workspace(ctx),
            path,
            approved_revision=approved_revision,
            store=store,
            source=source,
            warn=lambda message: typer.echo(f"Warning: {message}", err=True),
        )
        _result(ctx, result, content=True)


@app.command("create")
def create_cmd(
    ctx: typer.Context,
    path: Path = typer.Argument(..., help="Directory containing an authored CRAFT.md and optional supporting files"),
) -> None:
    """Create a craft in the draft store from an authored folder.

    CRAFT.md frontmatter holds the author's metadata without csp_spec, id or
    provenance, which create mints. The folder is left unchanged, unless it is
    a candidate folder from `csp craft candidates start`. That folder is removed
    once the craft is created.
    Returns craft_uri, revision, index and index_digest. A retryable failure may
    have created the craft. Its attempt object carries the craft_uri and revision.
    """
    from csp import __version__
    from csp.workflow.candidates import discard_created_candidate
    from csp.workflow.create import created_warnings, prepare_creation, publish_creation

    attempt: dict[str, str] = {}
    with _errors(ctx, attempt):
        ws = get_workspace(ctx)
        uri, revision = prepare_creation(
            ws, path, environment={"csp.client.name": "cli", "csp.client.version": __version__}
        )
        attempt.update(craft_uri=str(uri), revision=revision.digest)
        result = publish_creation(ws, uri, revision)
        for warning in created_warnings(revision):
            typer.echo(f"Warning: {warning}", err=True)
        discard_created_candidate(ws, path, lambda message: typer.echo(f"Warning: {message}", err=True))
        emit_json(ctx, {"craft_uri": str(result.uri), **project_mutation(result, content=True)})


@app.command("update")
def update_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Unpinned CraftUri of the existing publication"),
    path: Path = typer.Option(..., "--path", help="Directory containing the complete replacement revision"),
    approved_revision: str = typer.Option(
        ..., "--approved-revision", help="Digest of the replacement revision the user approved"
    ),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    source: str | None = typer.Option(None, "--source", help="Pinned source CraftUri for a copy or derivation"),
) -> None:
    """Publish a replacement revision only if the reviewed publication is still current.

    Content must already be cleaned and approved by the caller. Stores other than
    the draft store also require a cleared `csp craft audit` verdict for these exact bytes,
    recorded for the destination by auditing the working copy `csp craft clean` prepared for it.
    --approved-revision is the digest of the revision the user approved.
    Returns revision, index and index_digest in the JSON-RPC result.
    Conflicts require a new review. After a retryable failure, resending the identical command is safe.
    After a successful update, the working copy that `csp craft stage` made from the replaced
    revision is removed, because it is outdated. Stage the new revision to edit again.
    """
    with _errors(ctx):
        result = publication.update(
            get_workspace(ctx),
            craft_uri,
            path,
            approved_revision=approved_revision,
            expected_index_digest=expected_index_digest,
            source=source,
            warn=lambda message: typer.echo(f"Warning: {message}", err=True),
        )
        _result(ctx, result, content=True)


@app.command("deprecate")
def deprecate_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Unpinned craft URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str = typer.Option(..., "--reason", help="Reason for the deprecation"),
    replaced_by: list[str] | None = typer.Option(
        None, "--replaced-by", help="Replacement CraftUri (repeatable, most preferred first)"
    ),
) -> None:
    """Deprecate a craft, or discard a draft.

    A draft deprecated without --replaced-by is discarded: clean, publish and update
    refuse it until craft undeprecate restores it. Backend assigns the event
    time and returns index and index_digest.
    Conflicts require a new review. After a retryable failure, resending the identical command is safe.
    """
    with _errors(ctx):
        result = publication.deprecate(
            get_workspace(ctx),
            craft_uri,
            expected_index_digest=expected_index_digest,
            reason=reason,
            replaced_by=replaced_by,
        )
        _result(ctx, result, content=False)


@app.command("undeprecate")
def undeprecate_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Unpinned craft URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str = typer.Option(..., "--reason", help="Reason for clearing the deprecation"),
) -> None:
    """Clear a craft's deprecation, including a discarded draft.

    Returns index and index_digest. Conflicts require a new review.
    After a retryable failure, resending the identical command is safe.
    """
    with _errors(ctx):
        result = publication.deprecate(
            get_workspace(ctx), craft_uri, expected_index_digest=expected_index_digest, reason=reason, clear=True
        )
        _result(ctx, result, content=False)


@app.command("delete")
def delete_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Unpinned craft URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str | None = typer.Option(
        None, "--reason", help="Why the craft was deleted. Never restate the deleted content."
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm a deletion that cannot be undone"),
) -> None:
    """Delete a published craft and every revision. This cannot be undone.

    Requires admin access to the store and --yes. The store keeps a tombstone that
    reserves the craft ID. Returns the deleted craft's index. Copies may remain in backend history or caches.
    Rotate any exposed credential. After a retryable failure, resending the identical command is safe.
    """
    if not yes:
        raise typer.BadParameter("deletion cannot be undone; pass --yes to confirm")
    with _errors(ctx):
        result = publication.delete(
            get_workspace(ctx), craft_uri, expected_index_digest=expected_index_digest, reason=reason
        )
        emit_json(ctx, project_deletion(result))


revisions_app = typer.Typer(rich_markup_mode=RICH_MARKUP, no_args_is_help=True)
app.add_typer(revisions_app, name="revisions", help="Manage published revisions")


@revisions_app.command("revoke")
def revoke_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Pinned revision URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str = typer.Option(..., "--reason", help="Reason for the revocation"),
    replaced_by: list[str] | None = typer.Option(
        None, "--replaced-by", help="Replacement CraftUri (repeatable, most preferred first)"
    ),
) -> None:
    """Revoke one published revision with an explicit publication precondition.

    Backend assigns the event time.
    Returns the JSON-RPC result: index and index_digest.
    Conflicts require a new review. After a retryable failure, resending the identical command is safe.
    """
    with _errors(ctx):
        result = publication.revoke(
            get_workspace(ctx),
            craft_uri,
            expected_index_digest=expected_index_digest,
            reason=reason,
            replaced_by=replaced_by,
        )
        _result(ctx, result, content=False)


@revisions_app.command("unrevoke")
def unrevoke_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Pinned revision URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str = typer.Option(..., "--reason", help="Reason for clearing the revocation"),
) -> None:
    """Clear the revocation of one published revision.

    Returns index and index_digest. Conflicts require a new review.
    After a retryable failure, resending the identical command is safe.
    """
    with _errors(ctx):
        result = publication.revoke(
            get_workspace(ctx), craft_uri, expected_index_digest=expected_index_digest, reason=reason, clear=True
        )
        _result(ctx, result, content=False)


@revisions_app.command("delete")
def delete_revision_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="Pinned revision URI"),
    expected_index_digest: str = typer.Option(
        ..., "--expected-index-digest", help="Digest of the reviewed Craft index"
    ),
    reason: str | None = typer.Option(
        None, "--reason", help="Why the revision was deleted. Never restate the deleted content."
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm a deletion that cannot be undone"),
) -> None:
    """Delete the files of one published revision. This cannot be undone.

    Requires admin access to the store and --yes. The default revision cannot be
    deleted; select another with update first. The index keeps the revision's
    record, marked deleted. Returns the index and index_digest. Copies may remain in backend history or
    caches. Rotate any exposed credential. After a retryable failure, resending the identical command is safe.
    """
    if not yes:
        raise typer.BadParameter("deletion cannot be undone; pass --yes to confirm")
    with _errors(ctx):
        ws = get_workspace(ctx)
        result = publication.delete_revision(ws, craft_uri, expected_index_digest=expected_index_digest, reason=reason)
        emit_json(ctx, project_deletion(result))


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    store: str = typer.Argument(..., help="Store URI or known alias"),
    limit: int = typer.Option(DEFAULT_LIST_LIMIT, "--limit", min=1, max=MAX_LIST_LIMIT, help="Crafts per page"),
    cursor: str | None = typer.Option(None, "--cursor", help="The next_cursor of the previous page"),
    all_pages: bool = typer.Option(False, "--all-pages", help="Follow cursors until every craft is listed"),
) -> None:
    """List the crafts in one store, a page at a time.

    Lists every published Craft in name and ID order, including deprecated Crafts and
    Crafts with revoked defaults. Each entry shows its default revision digest.
    Pass the printed next_cursor to --cursor for the following page, or use
    --all-pages. If the cursor expires, start over without it. Append
    @<revision.digest> to the printed URI to identify the exact revision.
    """
    from csp.text import quoted_untrusted_text
    from csp.workflow.craft_list import list_crafts

    if all_pages and cursor is not None:
        raise typer.BadParameter("--all-pages lists every craft; omit --cursor", param_hint="--all-pages")
    with _errors(ctx):
        listing = list_crafts(get_workspace(ctx), store, cursor=cursor, limit=limit, all_pages=all_pages)
    if get_mode(ctx) == JSON:
        emit_json(ctx, listing.document())
    else:
        for entry in listing.crafts:
            statuses = []
            if entry.deprecated:
                statuses.append("deprecated")
            if entry.default_revision_revoked:
                statuses.append("default revision revoked")
            status = f"  ({', '.join(statuses)})" if statuses else ""
            kinds = ", ".join(entry.kinds)
            typer.echo(
                f"{entry.uri}  {quoted_untrusted_text(entry.name)}  {entry.updated_at}  "
                f"{kinds}  {entry.default_revision_digest}{status}"
            )
        if not listing.crafts:
            typer.echo("No crafts found.")
        if listing.next_cursor:
            typer.echo(f"More crafts follow. Continue with --cursor {listing.next_cursor}")


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    craft_uri: str = typer.Argument(..., help="CraftUri: <store_uri>#craft_<id>[@sha256:<digest>]"),
    file: list[str] | None = typer.Option(None, "--file", help="Manifest file to fetch and show (repeatable)."),
    compare: str | None = typer.Option(None, "--compare", help="Held revision digest to compare with this revision."),
    preview: bool = typer.Option(False, "--preview", help="Review the entrypoint without substituting preferences."),
) -> None:
    """Show a craft fetched through the RPC server registered for its store URI.

    Crafts in the local draft store are fetched from the file server that serves it.

    Showing CRAFT.md audits the guide. Selecting any other file requires a
    passing audit of the complete pinned revision before delivery. Repeat
    ``--file PATH`` to select additional files. Selected text files are displayed. For binary files, the
    output gives their local path. With no selection, show the entrypoint body,
    preferences, and remaining file inventory. Resolve every referenced preference
    before using the entrypoint. Use --preview to read the entrypoint with preferences
    unsubstituted and no use recorded. Compare also shows unsubstituted review text.
    Use --compare with the held revision digest to review every changed manifest
    file. A usable CRAFT.md records a verified content delivery. If the backend
    rejects an unpinned URI because its default is revoked, retry with the exact
    revision URI. A pinned revoked or audit-blocked revision is refused with
    index_digest and the Craft index in the JSON output.
    """
    from csp_sdk.model.errors import InvalidDataError
    from csp_sdk.model.identity import CraftUri as RemoteCraftUri

    ws = get_workspace(ctx)
    try:
        _show_remote(ctx, ws, RemoteCraftUri.parse(craft_uri), file or [], compare, preview=preview)
    except (InvalidDataError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


def _index_state(craft: FetchedCraft[CraftContent]) -> dict[str, object]:
    """Return the verified Craft index and its digest for JSON output."""
    index = craft.latest_index
    return {"index_digest": index.digest, "index": index.document()}


def fetch_audited_craft(
    ctx: typer.Context, ws: Workspace, craft_uri: CraftUri, files: list[str]
) -> VerifiedFetchReport:
    """Fetch and audit a craft before a command uses its content or declarations."""
    from csp.ops.verified_fetch import verified_fetch

    mode = get_mode(ctx)
    fetched = ws.fetched_fs_provider()
    try:
        servers = ws.rpc_servers(drafts=ws.is_draft_store(craft_uri.store))
    except ValueError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(2) from exc
    for path in files:
        if path == CRAFT_INDEX_FILENAME:
            emit_error(ctx, f"{CRAFT_INDEX_FILENAME} is not part of an immutable revision")
            raise typer.Exit(2)
    report = verified_fetch(
        servers,
        craft_uri,
        state_root=fetched.directory / "index",
        fetched=fetched,
        files=list(files) or None,
        trusted_stores=tuple(item.uri for item in ws.vault.stores_fs_provider().registrations() if item.trusted),
        store_users=ws.identity.store_users(craft_uri.store),
    )
    if report.craft is None:
        if mode == JSON:
            emit_json(
                ctx,
                {"craft": str(craft_uri), "errors": [failure.document() for failure in report.errors]},
            )
        else:
            messages = "\n".join(describe(failure.error) for failure in report.errors)
            emit_error(ctx, f"fetch failed: {messages}")
        raise typer.Exit(1)

    craft = report.craft
    state = _index_state(craft)
    try:
        craft.for_use()
    except OperationError as exc:
        emit_error(ctx, exc, craft=str(craft_uri), **state)
        raise typer.Exit(1) from exc

    # Lifecycle warnings (deprecated) display to the user; reason text is untrusted.
    index = craft.latest_index
    if index.deprecated is not None:
        successors = ", ".join(str(uri) for uri in index.deprecated.replaced_by)
        replaced = f"; replaced by {successors}" if successors else ""
        if any(uri.store != craft_uri.store for uri in index.deprecated.replaced_by):
            replaced += " [different store; review before following]"
        typer.echo(f"Warning: this craft is deprecated{replaced}", err=True)

    from csp.workflow.audit import AuditRequiredError, require_audited_fetch

    try:
        require_audited_fetch(ws, report)
    except AuditRequiredError as exc:
        if mode == JSON:
            emit_json(ctx, {"error": "audit_blocked", "craft": str(craft_uri), "message": str(exc), **state})
        else:
            emit_error(ctx, f"craft blocked by audit: {exc}")
        raise typer.Exit(1) from exc
    except OperationError as exc:
        emit_error(ctx, exc, craft=str(craft_uri), **state)
        raise typer.Exit(1) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        emit_error(ctx, exc, craft=str(craft_uri))
        raise typer.Exit(1) from exc

    return report


def _show_remote(
    ctx: typer.Context,
    ws: Workspace,
    craft_uri: CraftUri,
    files: list[str],
    compare: str | None = None,
    *,
    preview: bool = False,
) -> None:
    """Fetch, audit, and display a craft through a registered RPC server."""
    from csp.workflow.show import record_delivery, show_craft

    report = fetch_audited_craft(ctx, ws, craft_uri, files)
    craft = report.craft
    assert craft is not None
    mode = get_mode(ctx)
    try:
        shown = show_craft(ws, craft, files, preview=preview or compare is not None, local_binary_paths=True)
    except ValueError as exc:
        emit_error(ctx, exc)
        raise typer.Exit(2) from exc
    for warning in shown.warnings:
        typer.echo(f"Warning: {warning}", err=True)

    changes = []
    publisher_change = None
    if compare is not None:
        from csp.workspace.backend_connection import connect_store

        held = CraftUri.parse(f"{craft_uri.store}#{craft_uri.id}@{compare}")
        with _errors(ctx), connect_store(ws, craft_uri.store) as client:
            previous_craft = client.fetch_content(held)
            previous = previous_craft.revision.manifest
            craft.for_use()
            index = craft.latest_index
        old_publisher = previous_craft.latest_index.revisions[compare].by
        new_publisher = index.revisions[craft.revision.digest].by
        if old_publisher != new_publisher:
            publisher_change = {"before": old_publisher, "after": new_publisher}
        current = craft.revision.manifest
        for path in current.changed_paths(previous):
            before, after = previous.files.get(path), current.files.get(path)
            record = after or before
            assert record is not None
            changes.append(
                {
                    "path": path,
                    "change": "added" if before is None else "removed" if after is None else "changed",
                    "referenced": path in craft.revision.text,
                    "non_text": not record.media_type.startswith("text/"),
                    "executable_changed": (before.executable if before else False)
                    != (after.executable if after else False),
                }
            )

    result = RemoteCraftShowResult(
        uri=str(craft_uri),
        server=report.server or "",
        changes=changes,
        publisher_change=publisher_change,
        preferences=shown.preferences
        if mode == JSON
        else [item for item in shown.preferences if not item.get("blocked")],
        **shown.model_dump(exclude={"warnings", "status", "preferences"}),
    )
    if mode == JSON:
        emit_json(
            ctx,
            {
                **result.model_dump(by_alias=True, mode="json", exclude={"warnings"}),
                "status": shown.status,
                **_index_state(craft),
            },
        )
    else:
        if shown.status == "preview":
            typer.echo("Preview for review. Preferences have not been substituted.")
        elif shown.status == "preferences_required":
            typer.echo("The entrypoint needs valid, confirmed preferences.")
        render(result, mode)
    record_delivery(ws, craft_uri, craft, files, status=shown.status, context=ctx.obj.get("caller_context"))
