"""Output renderers for CSP result types.

Provides a ``render(result, mode)`` dispatcher backed by a registry of
type-specific renderer functions.  Command modules call ``render`` instead
of switching on mode inline.

Usage::

    from csp.commands.renderers import render
    render(report, mode)

Registering a new renderer::

    from csp.commands.renderers import _register
    @_register(MyResultType, "plain")
    def _(result: MyResultType) -> None:
        typer.echo(result.something)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import typer
from csp_sdk.errors import describe
from csp_sdk.model import CraftUri

from csp.ops.craft_credit import store_label
from csp.ops.results import error_text
from csp.ops.sessions import SessionSearchReport
from csp.ops.usage import UsageReport
from csp.workflow.init import InitCheckResult, InitResult
from csp.workflow.show import CraftShow
from csp.workspace.vault import display_path

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_REGISTRY: dict[tuple[type, str], Callable[[Any], None]] = {}


def _register(result_type: type, mode: str) -> Callable:
    """Decorator factory that registers a renderer for (result_type, mode)."""

    def decorator(fn: Callable[[Any], None]) -> Callable[[Any], None]:
        _REGISTRY[(result_type, mode)] = fn
        return fn

    return decorator


def _render_json_generic(result: Any) -> None:
    """Generic JSON renderer.  Works for any type with model_dump."""
    if hasattr(result, "model_dump"):
        # mode="json" so leaf types stdlib json.dumps can't handle on its own
        # (Path, datetime, non-str enums -- e.g. CraftSummary.path) come out
        # as JSON-safe primitives instead of raising in json.dumps below.
        typer.echo(json.dumps(result.model_dump(by_alias=True, mode="json", exclude_none=True), separators=(",", ":")))
    else:
        typer.echo(json.dumps(result, separators=(",", ":")))


@_register(SessionSearchReport, "json")
def _session_search_json(report: SessionSearchReport) -> None:
    from dataclasses import asdict

    data: dict[str, Any] = {"pattern": report.pattern, "truncated": report.truncated}
    if report.files_only:
        data["files"] = [file.path for file in report.files]
    else:
        data.update(total_matches=report.total_matches, files=[asdict(file) for file in report.files])
    typer.echo(json.dumps(data, separators=(",", ":")))


@_register(SessionSearchReport, "plain")
def _session_search_plain(report: SessionSearchReport) -> None:
    for file in report.files:
        if report.files_only:
            typer.echo(file.path)
            continue
        for match in file.matches:
            typer.echo(f"{file.path}:{match.lineno}:{match.snippet}")
        if file.overflow:
            typer.echo(f"{file.path}: ... {file.overflow} more match(es)")
    if not report.files and not report.files_only:
        typer.echo("No matches found.")
    if report.truncated:
        typer.echo("Result limit reached. Increase --limit to search more matching sessions.", err=True)


@_register(SessionSearchReport, "rich")
def _session_search_rich(report: SessionSearchReport) -> None:
    import re

    from rich.console import Console
    from rich.panel import Panel
    from rich.text import Text

    if report.files_only:
        _session_search_plain(report)
        return
    console = Console(highlight=False)
    compiled = re.compile(report.pattern, re.IGNORECASE)
    for file in report.files:
        body = Text()
        for match in file.matches:
            snippet = Text(match.snippet)
            snippet.highlight_regex(compiled, style="bold yellow")
            body.append(f"{match.lineno:>5}  ", style="dim")
            body.append(snippet)
            body.append("\n")
        if file.overflow:
            body.append(f"       … {file.overflow} more match(es)", style="dim")
        console.print(
            Panel(
                body,
                title=Text(display_path(Path(file.path)), style="cyan"),
                title_align="left",
                subtitle=f"{len(file.matches) + file.overflow} matching lines",
                border_style="dim",
            )
        )
    if report.files:
        console.print(f"{report.total_matches} matching lines across {len(report.files)} sessions")
    else:
        console.print("[dim]No matches found.[/dim]")
    if report.truncated:
        Console(stderr=True).print("Result limit reached. Increase --limit to search more matching sessions.")


def _plural(word: str, n: int) -> str:
    """Pluralize *word* for *n*, skipping words already plural (e.g. "crafts")."""
    if n == 1 or word.endswith("s"):
        return word
    return f"{word}s"


def render(result: Any, mode: str) -> None:
    """Dispatch to the registered renderer for the result type and mode.

    Falls back to :func:`_render_json_generic` for JSON mode when no
    specific renderer is registered.
    """
    fn = _REGISTRY.get((type(result), mode))
    if fn:
        fn(result)
    elif mode == "json":
        _render_json_generic(result)


# ---------------------------------------------------------------------------
# Craft usage reports
# ---------------------------------------------------------------------------


def _usage_totals(report: UsageReport) -> list[tuple[str, str]]:
    local = report.local
    return [
        ("Loads", str(local.loads)),
        ("Crafts loaded", str(local.crafts)),
        ("Conversations", str(local.conversations)),
        ("Last loaded", local.last_loaded_at or "never"),
    ]


def _usage_notes(report: UsageReport) -> list[str]:
    notes = ["Conversations in the totals are distinct across crafts, so they need not equal the column sum."]
    if len(report.crafts) < report.local.crafts:
        notes.insert(0, f"Showing {len(report.crafts)} of {report.local.crafts} crafts. Use --limit to show more.")
    return notes


@_register(UsageReport, "plain")
def _usage_plain(report: UsageReport) -> None:
    typer.echo("Craft usage (local)\n")
    for label, value in _usage_totals(report):
        typer.echo(f"  {label:<15}{value}")
    if not report.crafts:
        typer.echo("\nNo craft usage recorded yet.")
        return
    typer.echo("\nMost used")
    typer.echo(f"  {'#':>2}  {'Loads':>5}  {'Convs':>5}  {'Last loaded':<26}Craft")
    for i, entry in enumerate(report.crafts, 1):
        typer.echo(
            f"  {i:>2}  {entry.loads:>5}  {entry.conversations:>5}  "
            f"{entry.last_loaded_at or 'unknown':<26}{entry.craft_uri}"
        )
    typer.echo("")
    for note in _usage_notes(report):
        typer.echo(note)


@_register(UsageReport, "rich")
def _usage_rich(report: UsageReport) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    console = Console()
    console.print("[bold]Craft usage (local)[/bold]\n")
    for label, value in _usage_totals(report):
        console.print(f"  {label:<15}{escape(value)}")
    if not report.crafts:
        console.print("\n[dim]No craft usage recorded yet.[/dim]")
        return
    table = Table(title="Most used", title_style="bold", title_justify="left", box=None, pad_edge=False)
    table.add_column("#", justify="right")
    table.add_column("Loads", justify="right")
    table.add_column("Convs", justify="right")
    table.add_column("Last loaded", no_wrap=True)
    table.add_column("Craft", style="cyan", overflow="fold")
    for i, entry in enumerate(report.crafts, 1):
        table.add_row(
            str(i),
            str(entry.loads),
            str(entry.conversations),
            escape(entry.last_loaded_at or "unknown"),
            escape(entry.craft_uri),
        )
    console.print()
    console.print(table)
    console.print()
    for note in _usage_notes(report):
        console.print(f"[dim]{escape(note)}[/dim]")


# ---------------------------------------------------------------------------
# Initialization renderers
# ---------------------------------------------------------------------------


@_register(InitCheckResult, "plain")
@_register(InitCheckResult, "rich")
def _init_check(result: InitCheckResult) -> None:
    if result.ready:
        typer.echo("CSP setup is ready.")
    for finding in result.findings:
        typer.echo(f"{finding.id}: {finding.message}")
        if finding.fix_command:
            typer.echo(f"  Run: {finding.fix_command}")


@_register(InitResult, "plain")
def _init_plain(result: InitResult) -> None:
    for s in result.steps:
        status = "OK" if s.status == "ok" else f"FAIL: {error_text(s.error) if s.error is not None else ''}"
        typer.echo(f"  {status}  {s.step}")
    if result.success:
        typer.echo("")
        typer.echo("CSP initialized.")


@_register(InitResult, "rich")
def _init_rich(result: InitResult) -> None:
    from rich.console import Console
    from rich.markup import escape

    console = Console()
    for s in result.steps:
        icon = "[green]OK[/green]" if s.status == "ok" else "[red]FAIL[/red]"
        console.print(f"  {icon}  {escape(s.step)}")
        if s.error is not None:
            console.print(f"    {escape(error_text(s.error))}")
    if result.success:
        console.print("\n[bold green]CSP initialized.[/bold green]")


# ---------------------------------------------------------------------------
# StatusReport renderers
# ---------------------------------------------------------------------------

from csp.workflow.status import AccessReport, DraftsInfo, StatusReport, StoreStatus  # noqa: E402


def _default_destination(report: StatusReport) -> StoreStatus | None:
    """Return cached metadata for the configured default destination."""
    return next((s for s in report.stores if s.uri == report.default_destination), None)


def _store_settings(store: StoreStatus) -> str:
    return ", ".join(
        label
        for enabled, label in (
            (store.draft, "drafts"),
            (store.source, "source"),
            (store.trusted, "trusted"),
            (store.destination, "destination"),
            (store.default_destination, "default destination"),
        )
        if enabled
    )


def _store_result(store: StoreStatus) -> str:
    if store.error is not None:
        return f"error: {error_text(store.error)}"
    if store.name is None and store.audience_scope is None:
        return "not checked"
    return f"valid · {store.audience_scope or 'audience unavailable'}"


def _draft_breakdown(drafts: DraftsInfo) -> str:
    """Return a "N active, N deprecated" summary of draft lifecycle states."""
    return ", ".join(
        f"{count} {label}" for label, count in (("active", drafts.active), ("deprecated", drafts.deprecated)) if count
    )


def _version_line(report: StatusReport) -> str:
    line = report.version
    if report.workspace_version not in ("", report.version):
        line += f" (workspace initialized with {report.workspace_version})"
    return line


@_register(AccessReport, "plain")
@_register(AccessReport, "rich")
def _access(report: AccessReport) -> None:
    typer.echo(f"Access: {'ok' if report.ok else 'failed'}")
    for check in report.checks:
        if check.ok:
            typer.echo(f"  - {check.name}  ok")
        else:
            typer.echo(f"  - {check.name}  failed ({check.failure}): {check.error}")


@_register(StatusReport, "plain")
def _status_plain(report: StatusReport) -> None:
    typer.echo(f"CSP version: {_version_line(report)}")
    typer.echo(f"Workspace: {report.workspace}")

    # 1. Attention: anything that needs action, first so it's never scrolled past.
    if report.errors:
        typer.echo(f"Errors: {json.dumps({name: error_text(error) for name, error in report.errors.items()})}")

    if report.health:
        typer.echo(f"Health: {len(report.health)} {_plural('issue', len(report.health))}")
        for h in report.health:
            fix = f"  fix: {h.fix_command}" if h.fix_command else "  (manual step required)"
            typer.echo(f"  - [{h.severity.value}] {h.id}: {h.message}{fix}")
    else:
        typer.echo(f"Health: {'ok' if report.healthy else 'failed'}")

    # 2. Identity & inventory: what CSP is and what's in it.
    selected = _default_destination(report)
    if selected:
        typer.echo(f"Default destination store: {selected.alias or selected.name or selected.uri}  ({selected.uri})")
    else:
        typer.echo(f"Default destination store: {report.default_destination or '(none)'}")

    breakdown = _draft_breakdown(report.drafts)
    typer.echo(f"Draft crafts: {report.drafts.total}" + (f" ({breakdown})" if breakdown else ""))

    typer.echo(f"Sessions: {report.sessions.total} total, {report.sessions.unprocessed} unprocessed")

    typer.echo(f"Servers: {len(report.servers)}")
    for server in report.servers:
        result = f"error: {error_text(server.error)}" if server.error is not None else "ready"
        typer.echo(f"  - {server.name}  [{', '.join(server.schemes)}]  {result}")

    typer.echo(f"Stores: {len(report.stores)}")
    for store in report.stores:
        label = store.alias or store.name or ("drafts" if store.draft else store.uri)
        typer.echo(f"  - {label}  ({store.uri})  [{_store_settings(store)}]")
        typer.echo(f"      server={store.server or '(none)'}  {_store_result(store)}")


@_register(StatusReport, "rich")
def _status_rich(report: StatusReport) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.panel import Panel

    # Rich's automatic ReprHighlighter would otherwise recolor numbers, dates,
    # times, and URLs on top of (or inside) our explicit markup and link tags.
    console = Console(highlight=False)

    console.print(f"[bold]CSP version:[/bold] {escape(_version_line(report))}")
    console.print(f"[bold]Workspace:[/bold] {escape(report.workspace)}")

    # 1. Attention: anything that needs action, first so it's never scrolled past.
    if report.errors:
        errors = {name: error_text(error) for name, error in report.errors.items()}
        console.print(f"[bold red]Errors:[/bold red] {escape(json.dumps(errors))}")

    if report.health:
        console.print("[bold]Health[/bold]")
        for h in report.health:
            sev_style = "red" if h.severity.value == "error" else "yellow"
            fix = escape(h.fix_command) if h.fix_command else "(manual step required)"
            console.print(
                Panel(
                    f"{escape(h.message)}\n[dim]fix:[/dim] {fix}",
                    title=f"[{sev_style}]{h.severity.value}[/{sev_style}] · {escape(h.id)}",
                    title_align="left",
                    border_style=sev_style,
                    expand=False,
                )
            )
    else:
        console.print(f"[bold]Health:[/bold] {'ok' if report.healthy else 'failed'}")

    # 2. Identity & inventory: what CSP is and what's in it.
    selected = _default_destination(report)
    if selected:
        console.print(
            "[bold]Default destination store:[/bold] "
            f"[bold cyan]{escape(selected.alias or selected.name or selected.uri)}[/bold cyan]  "
            f"({escape(selected.uri)})"
        )
    else:
        console.print(f"[bold]Default destination store:[/bold] {escape(report.default_destination) or '(none)'}")

    breakdown = _draft_breakdown(report.drafts)
    crafts_line = f"[bold]Draft crafts:[/bold] {report.drafts.total}"
    if breakdown:
        crafts_line += f" ({escape(breakdown)})"
    console.print(crafts_line)

    console.print(f"[bold]Sessions:[/bold] {report.sessions.total} total, {report.sessions.unprocessed} unprocessed")

    console.print(f"[bold]Servers:[/bold] {len(report.servers)}")
    for server in report.servers:
        result = f"error: {error_text(server.error)}" if server.error is not None else "ready"
        style = "red" if server.error is not None else "green"
        console.print(
            f"  [bold cyan]{escape(server.name)}[/bold cyan]  "
            f"{escape('[' + ', '.join(server.schemes) + ']')}  [{style}]{escape(result)}[/{style}]"
        )

    console.print(f"[bold]Stores:[/bold] {len(report.stores)}")
    for store in report.stores:
        label = store.alias or store.name or ("drafts" if store.draft else store.uri)
        console.print(
            f"  [bold cyan]{escape(label)}[/bold cyan]  ({escape(store.uri)})  "
            f"{escape('[' + _store_settings(store) + ']')}"
        )
        style = "red" if store.error is not None else "green"
        console.print(
            f"      server={escape(store.server or '(none)')}  [{style}]{escape(_store_result(store))}[/{style}]"
        )


# ---------------------------------------------------------------------------
# Federated search
# ---------------------------------------------------------------------------
from csp.ops.federated_search import FederatedSearchReport  # noqa: E402
from csp.text import discovery_metadata, quoted_untrusted_text, untrusted_text  # noqa: E402


def _match_text(m: object) -> str:
    from csp_sdk.backend.search import ContentMatch, MetadataMatch

    if isinstance(m, MetadataMatch):
        return f"{untrusted_text(m.field)}: {quoted_untrusted_text(m.text)}"
    if isinstance(m, ContentMatch):
        return f"{quoted_untrusted_text(m.path)}:{m.start_line}-{m.end_line}: {quoted_untrusted_text(m.text)}"
    return str(m)


@_register(FederatedSearchReport, "plain")
def _render_federated_plain(report: FederatedSearchReport) -> None:
    for fh in report.hits:
        craft = fh.hit.craft
        name = quoted_untrusted_text(craft.name)
        typer.echo(f"[{fh.server}] {craft.uri}  {name}")
        if authors := _search_metadata(craft.raw).get("authors"):
            typer.echo(f"    {_contributor_credits(authors)}")
        if report.craft_id is not None:
            typer.echo(f"    Default revision {craft.default_revision_digest}")
        if report.pattern is None and craft.description:
            typer.echo(f"    {quoted_untrusted_text(craft.description, 240)}")
        for m in fh.hit.matches:
            typer.echo(f"    {_match_text(m)}")
        if fh.hit.matches_truncated:
            typer.echo("    ... matches truncated")
    for failure in report.errors:
        message = describe(failure.error).replace("\n", "\n    ")
        where = f" store {failure.store}" if failure.store is not None else ""
        typer.echo(f"[{failure.server}]{where} error: {message}")
    for skip in report.skipped:
        typer.echo(f"[{skip.server}] skipped: {skip.detail}")
    if not report.hits and not report.errors:
        typer.echo("No crafts found." if report.pattern is None and report.craft_id is None else "No matches found.")


def _search_metadata(summary: bytes) -> dict:
    """Project lifecycle details and contributor credits for search display."""
    data = discovery_metadata(json.loads(summary))
    result = {"updated_at": data.get("updated_at"), "deprecated": data.get("deprecated")}
    if "authors" in data:
        result["authors"] = data["authors"]
    return result


def _contributor_credits(authors: list[str] | tuple[str, ...]) -> str:
    return "Contributor credits: " + ", ".join(map(json.dumps, authors))


def _federated_document(report: FederatedSearchReport) -> dict:
    return {
        "pattern": report.pattern,
        "total_hits": report.total_hits,
        "hits": [
            {
                "server": fh.server,
                "uri": str(fh.hit.craft.uri),
                "name": untrusted_text(fh.hit.craft.name),
                "description": untrusted_text(fh.hit.craft.description),
                "revision": fh.hit.craft.default_revision_digest,
                **({"browser_url": fh.hit.browser_url} if fh.hit.browser_url is not None else {}),
                **_search_metadata(fh.hit.craft.raw),
                "matches": [_match_text(m) for m in fh.hit.matches],
                "matches_truncated": fh.hit.matches_truncated,
            }
            for fh in report.hits
        ],
        "errors": [failure.document() for failure in report.errors],
        "skipped": [{"server": s.server, "detail": str(s.detail)} for s in report.skipped],
    }


@_register(FederatedSearchReport, "json")
def _render_federated_json(report: FederatedSearchReport) -> None:
    typer.echo(json.dumps(_federated_document(report), separators=(",", ":")))


@_register(FederatedSearchReport, "candidates")
def _render_federated_candidates(report: FederatedSearchReport) -> None:
    """Print the ranking payload, without excerpts that repeat the name or description."""
    full = _federated_document(report)
    candidates = [
        {key: hit[key] for key in ("uri", "revision", "name", "description", "deprecated", "authors") if key in hit}
        | {"matches": [m for m in hit["matches"] if not m.startswith(("name: ", "description: "))]}
        for hit in full["hits"]
    ]
    out = {"query": report.pattern, "candidates": candidates, "errors": full["errors"], "skipped": full["skipped"]}
    # One value per line, so a reader can page through a payload too large to show at once.
    typer.echo(json.dumps(out, indent=0, separators=(",", ":")))


@_register(FederatedSearchReport, "rich")
def _render_federated_rich(report: FederatedSearchReport) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.panel import Panel
    from rich.text import Text

    console = Console(highlight=False)

    for fh in report.hits:
        craft = fh.hit.craft
        description = quoted_untrusted_text(craft.description, 240)
        name = quoted_untrusted_text(craft.name)
        lines = [f"[dim]{escape(description)}[/dim]"] if description else []
        if authors := _search_metadata(craft.raw).get("authors"):
            lines.append(escape(_contributor_credits(authors)))
        if report.craft_id is not None:
            lines.append(f"Default revision {craft.default_revision_digest}")
        for m in fh.hit.matches:
            lines.append(f"  {escape(_match_text(m))}")
        if fh.hit.matches_truncated:
            lines.append("[dim]  … matches truncated[/dim]")
        console.print(
            Panel(
                Text.from_markup("\n".join(lines)) if lines else Text(""),
                title=f"[cyan]{escape(name)}[/cyan] [dim]{escape(str(craft.uri))}[/dim]",
                title_align="left",
                subtitle=f"[dim]{escape(fh.server)}[/dim]",
                subtitle_align="right",
                border_style="dim",
                padding=(0, 1),
            )
        )

    for failure in report.errors:
        where = f" store {failure.store}" if failure.store is not None else ""
        console.print(
            f"[yellow]\\[{escape(failure.server)}]{escape(where)} error: {escape(describe(failure.error))}[/yellow]"
        )

    for skip in report.skipped:
        console.print(f"[dim]\\[{escape(skip.server)}] skipped: {escape(str(skip.detail))}[/dim]")

    total = report.total_hits
    noun = "craft" if report.pattern is None and report.craft_id is None else "hit"
    console.print(
        f"\n[bold green]{total}[/bold green] {noun}{'s' if total != 1 else ''}"
        + (f" for [bold]{escape(repr(report.pattern))}[/bold]" if report.pattern is not None else "")
        + (
            f" ([yellow]{len(report.errors)}[/yellow] backend error{'s' if len(report.errors) != 1 else ''})"
            if report.errors
            else ""
        )
        + (f" ([dim]{len(report.skipped)} skipped[/dim])" if report.skipped else "")
    )


# ---------------------------------------------------------------------------
# Remote craft show
# ---------------------------------------------------------------------------


class RemoteCraftShowResult(CraftShow):
    """One verified craft fetched through a registered RPC server."""

    uri: str
    server: str
    changes: list[dict[str, Any]] = []
    publisher_change: dict[str, str] | None = None


def _pref_lines(preferences: list[dict[str, Any]]) -> list[str]:
    lines = []
    for p in preferences:
        if p.get("value") is not None:
            lines.append(f"  {p['key']} = {p['value']}")
        else:
            acquire = p.get("acquire") or "no acquisition instructions"
            lines.append(f"  {p['key']} (unset) -- ask the user: {acquire}")
    return lines


def _available_lines(result: "RemoteCraftShowResult") -> list[str]:
    shown = {f["path"] for f in result.files}
    extra = [p for p in result.asset_paths if p not in shown]
    if not extra:
        return []
    return ["additional files (fetch with --file):", *[f"  {p}" for p in extra]]


def _change_lines(changes: list[dict[str, Any]]) -> list[str]:
    """Keep every manifest change visible and mark additional review concerns."""
    lines = []
    for item in changes:
        flags = [
            label
            for key, label in (
                ("referenced", "mentioned in body"),
                ("non_text", "non-text media type"),
                ("executable_changed", "executable state changed"),
            )
            if item[key]
        ]
        suffix = " [" + ", ".join(flags) + "]" if flags else ""
        lines.append(f"{item['change']}: {item['path']}{suffix}")
    return lines


def _attribution_lines(result: RemoteCraftShowResult) -> list[str]:
    store = store_label(CraftUri.parse(result.uri).store) if result.uri else ""
    publisher_label = f"Published to {json.dumps(store)} by" if store else "Published in this store by"
    lines = [
        _contributor_credits(result.authors),
        f"Credited for this revision: {json.dumps(result.revision_author)}",
        f"{publisher_label} {json.dumps(result.store_publisher)}",
    ]
    if result.upstream_revision is not None:
        lines.append(f"Upstream revision: {json.dumps(result.upstream_revision)}")
    return lines


@_register(RemoteCraftShowResult, "plain")
def _remote_craft_show_plain(result: RemoteCraftShowResult) -> None:
    typer.echo(f"{result.name}  [{result.server}]  {result.revision}")
    for line in _attribution_lines(result):
        typer.echo(line)
    if result.publisher_change:
        typer.echo(f"Publisher changed: {result.publisher_change['before']} -> {result.publisher_change['after']}")
    for line in _change_lines(result.changes):
        typer.echo(line)
    if result.description:
        typer.echo(result.description)
    for line in _pref_lines(result.preferences):
        typer.echo(line)
    for line in _available_lines(result):
        typer.echo(line)
    if result.craft_text:
        typer.echo("---")
        typer.echo(result.craft_text)
    for f in result.files:
        typer.echo(f"--- {f['path']} ---")
        typer.echo(f["local_path"] if "local_path" in f else f["text"])


@_register(RemoteCraftShowResult, "json")
def _remote_craft_show_json(result: RemoteCraftShowResult) -> None:
    typer.echo(result.model_dump_json(by_alias=True))


@_register(RemoteCraftShowResult, "rich")
def _remote_craft_show_rich(result: RemoteCraftShowResult) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.panel import Panel
    from rich.text import Text

    console = Console(highlight=False)
    header = f"[cyan]{escape(result.name)}[/cyan] [dim]{escape(result.uri)}[/dim]"
    body_lines = [f"[dim]{escape(result.description)}[/dim]"] if result.description else []
    body_lines.extend(map(escape, _attribution_lines(result)))
    if result.publisher_change:
        body_lines.append(
            escape(f"Publisher changed: {result.publisher_change['before']} -> {result.publisher_change['after']}")
        )
    body_lines += [escape(line) for line in _change_lines(result.changes)]
    body_lines += [escape(line) for line in _pref_lines(result.preferences)]
    body_lines += [escape(line) for line in _available_lines(result)]
    if result.craft_text:
        body_lines += ["", escape(result.craft_text)]
    console.print(
        Panel(
            Text.from_markup("\n".join(body_lines)),
            title=header,
            title_align="left",
            subtitle=f"[dim]{escape(result.revision)}[/dim]",
            subtitle_align="right",
            border_style="dim",
            padding=(0, 1),
        )
    )
    for f in result.files:
        console.print(
            Panel(
                Text.from_markup(escape(f["local_path"] if "local_path" in f else f["text"])),
                title=f"[dim]{escape(f['path'])}[/dim]",
                title_align="left",
                border_style="dim",
                padding=(0, 1),
            )
        )
