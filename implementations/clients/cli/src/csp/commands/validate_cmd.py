"""Streaming validation reports for local drafts and file stores."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

import click
import typer
from csp_sdk.model.errors import CspError
from csp_sdk.model.identity import CraftUri, StoreUri
from rich.console import Console
from rich.markup import escape

from csp.commands.output import JSON, MODE, PLAIN, RICH_MARKUP, apply_global_overrides, emit_error, emit_json, get_mode
from csp.workflow import ranking
from csp.workflow.document_validation import ValidationResult, validate_file_store, validate_local
from csp.workspace import get_workspace
from csp.workspace.store_registry import resolve_store_uri

app = typer.Typer(
    rich_markup_mode=RICH_MARKUP,
    context_settings={"allow_interspersed_args": True},
    epilog=(
        "\b\nExamples\n"
        "  csp validate ./draft/CRAFT.md\n"
        "  csp validate ./draft/\n"
        "  csp validate ./draft/preferences.yml\n"
        "  csp validate ./csp_store.json\n"
        "  csp validate csp+file:///srv/crafts\n"
        "  csp validate 'csp+file:///srv/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq'\n"
        "  csp validate ./draft/ --output json"
    ),
)


def _print_result(console: Console, result: ValidationResult) -> None:
    labels = {"valid": ("PASS", "green"), "invalid": ("FAIL", "red"), "incomplete": ("ERROR", "yellow")}
    label, color = labels[result.status]
    title = {"craft": "Craft", "preferences": "Preferences", "store_metadata": "Store metadata"}.get(
        result.type or "", "Validation"
    )
    console.print(f"[bold]{title} {escape(result.input)}[/bold]")
    console.print(f"  [{color}]{label}[/{color}]")
    for issue in result.issues:
        where = ": ".join(part for part in (issue.path, issue.field) if part)
        detail = f"{where}: {issue.message}" if where else issue.message
        console.print(f"    {escape(detail)} [{color}]({escape(issue.code)})[/{color}]")


@app.callback(invoke_without_command=True)
def validate(
    ctx: typer.Context,
    target: str = typer.Argument(..., help="Local file, Craft directory, file store URI or alias, or file CraftUri."),
    candidates: typer.FileText | None = typer.Option(
        None, "--candidates", encoding="utf-8", help="Validate TARGET as ranked JSON against this candidate payload"
    ),
    output: str = typer.Option(MODE, "--output", hidden=True),
    debug: bool = typer.Option(False, "--debug", hidden=True),
) -> None:
    """Validate crafts, preferences, and store metadata.

    Local files are CRAFT.md, preferences.yml, or csp_store.json.
    A Craft directory includes supporting files and local preferences.
    Local drafts do not require a manifest.

    A file store or CraftUri also checks preferences saved for that store.

    A file CraftUri checks its pinned or default revision. A file StoreUri
    checks store metadata and every Craft's default revision, including revoked
    defaults. File store aliases are accepted when no local path matches.
    File URIs are read directly from disk.

    JSON output streams one result per check, followed by a summary.
    With --candidates, TARGET is a ranked JSON result; output is the validated result.
    Exit codes: 0 valid, 1 invalid or incomplete, 2 invalid usage.
    """
    apply_global_overrides(ctx, output, debug)
    if candidates is not None:
        try:
            with click.open_file(target, encoding="utf-8") as result:
                emit_json(ctx, ranking.validate_craft_ranking(json.load(candidates), json.load(result)))
        except (OSError, ValueError) as exc:
            emit_error(ctx, exc)
            raise typer.Exit(1) from exc
        return
    ws = get_workspace(ctx, access=False)
    state = None
    if ws.root.exists():
        ws = get_workspace(ctx)
        state = ws.vault.craft_state_fs_provider()
    uri: CraftUri | StoreUri | None = None
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
        try:
            uri = CraftUri.parse(target) if "#" in target else StoreUri(target)
        except CspError as exc:
            raise typer.BadParameter(str(exc), param_hint="TARGET") from exc
    elif not Path(target).exists() and state is not None:
        try:
            entries = ws.vault.stores_fs_provider().registrations()
        except (OSError, ValueError) as exc:
            raise typer.BadParameter(str(exc), param_hint="TARGET") from exc
        if any(entry.alias == target for entry in entries):
            uri = resolve_store_uri(target, entries)
    if uri is not None:
        store = uri.store if isinstance(uri, CraftUri) else uri
        if store.scheme != "csp+file":
            raise typer.BadParameter("only local file URIs are supported", param_hint="TARGET")
    results = validate_local(Path(target)) if uri is None else validate_file_store(uri, state=state)
    mode = get_mode(ctx)
    console = Console(no_color=mode == PLAIN, highlight=False)
    passed = failed = 0
    incomplete = False
    for result in results:
        passed += result.status == "valid"
        failed += result.status == "invalid"
        incomplete |= result.status == "incomplete"
        if mode == JSON:
            record = {key: value for key, value in asdict(result).items() if value is not None}
            record["issues"] = [
                {key: value for key, value in asdict(issue).items() if value is not None} for issue in result.issues
            ]
            emit_json(ctx, {"event_type": "result", **record})
        else:
            _print_result(console, result)
            console.print()
    status = "incomplete" if incomplete else "invalid" if failed else "valid"
    if mode == JSON:
        emit_json(ctx, {"event_type": "summary", "input": target, "status": status, "passed": passed, "failed": failed})
    else:
        color = {"valid": "green", "invalid": "red", "incomplete": "yellow"}[status]
        console.print(
            f"[{color}]{passed} passed, {failed} failed[/{color}]" + ("; validation incomplete" if incomplete else "")
        )
    raise typer.Exit(0 if status == "valid" else 1)
