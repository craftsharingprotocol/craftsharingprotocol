"""Render the CLI command reference from Click help without running commands."""

import re
import sys
from pathlib import Path

from csp.commands._startup import GLOBAL_FLAG_OPTIONS, GLOBAL_VALUE_OPTIONS

# Full-line patterns: if a line matches, drop it AND any following indented
# continuation lines (wrapped text that belongs to the same option).
_DROP_LINE_PATTERNS = [
    re.compile(r"^\s+--help\b"),
    re.compile(r"^\s+--install-completion\b"),
    re.compile(r"^\s+--show-completion\b"),
]

# Inline substitutions applied to surviving lines.
_INLINE_SUBS = [
    # Strip standalone: [default: /abs/path]
    (re.compile(r"\s*\[default: /[^\]]*\]"), ""),
    # Normalize absolute home paths to ~/ so output is stable across machines.
    # Handles both single-line and wrapped continuation forms.
    (re.compile(r"/(?:Users|home)/[^/\s\]]+/"), "~/"),
]


def clean_help_text(text: str) -> str:
    """Strip Rich markup and universal noise from a help string."""
    text = re.sub(r"\[/?[a-zA-Z0-9_ /#:]+\]", "", text)  # Rich markup
    text = text.replace("{", "\\{").replace("}", "\\}")  # escape for MDX
    text = text.replace("<", "\\<").replace(">", "\\>")  # escape for MDX

    lines = text.splitlines()
    result: list[str] = []
    skip_continuations = False

    for line in lines:
        # A continuation line starts with more whitespace than an option flag
        # (options are indented 2 spaces; continuations are indented further).
        is_continuation = bool(re.match(r"^\s{10,}", line)) and line.strip()

        if skip_continuations and is_continuation:
            continue
        skip_continuations = False

        if any(p.match(line) for p in _DROP_LINE_PATTERNS):
            skip_continuations = True
            continue

        # Apply inline substitutions
        for pattern, replacement in _INLINE_SUBS:
            line = pattern.sub(replacement, line)

        result.append(line.rstrip())

    # Remove empty section headers (e.g. "Options:" with nothing beneath)
    cleaned: list[str] = []
    for i, line in enumerate(result):
        if re.match(r"^(Options|Arguments):\s*$", line):
            # Look ahead: skip blank lines, check if next content is a new section
            j = i + 1
            while j < len(result) and not result[j].strip():
                j += 1
            if j >= len(result) or re.match(r"^(Commands|Options|Arguments|Usage):", result[j].strip()):
                continue  # drop this empty header
        cleaned.append(line)

    # Collapse runs of blank lines
    final: list[str] = []
    prev_blank = False
    for line in cleaned:
        is_blank = not line.strip()
        if is_blank and prev_blank:
            continue
        final.append(line)
        prev_blank = is_blank

    return "\n".join(final)


def _get_cli():
    import os

    os.environ["CSP_OUTPUT"] = "plain"
    import typer

    from csp.cli import app  # noqa: PLC0415

    return typer.main.get_command(app)


# ── structured markdown rendering ─────────────────────────────────────────────


def _usage_string(ctx) -> str:
    """Build a compact usage string from context (no wrapping)."""
    return " ".join([ctx.command_path, *ctx.command.collect_usage_pieces(ctx)])


_HIDDEN_OPTS = {"--install-completion", "--show-completion", "--help"}


def _render_options_table(params, skip_opts: set[str] | None = None) -> list[str]:
    import click

    blocked = _HIDDEN_OPTS | (skip_opts or set())
    opts = [
        p for p in params if isinstance(p, click.Option) and not p.is_eager and not any(o in blocked for o in p.opts)
    ]
    if not opts:
        return []

    lines = ["## Options", ""]
    lines.append("| Flag | Description |")
    lines.append("| ---- | ----------- |")
    for opt in opts:
        # secondary_opts carries the off-switch of a boolean pair
        # (`--auto-merge/--no-auto-merge`), which opts alone omits.
        flags = ", ".join(f"`{f}`" for f in [*opt.opts, *opt.secondary_opts])
        help_text = clean_help_text(opt.help or "")
        # Append env var hint if present
        if opt.envvar:
            env = opt.envvar if isinstance(opt.envvar, str) else opt.envvar[0]
            help_text = f"{help_text} (env: `{env}`)".strip()
        # Append default if non-trivial
        if opt.default is not None and opt.default is not False and opt.show_default:
            default_str = str(opt.default).replace(str(Path.home()), "~")
            help_text = f"{help_text} [default: `{default_str}`]".strip()
        if opt.required:
            help_text = f"**Required.** {help_text}".strip()
        # Escape pipe chars inside cells
        help_text = help_text.replace("|", "\\|")
        lines.append(f"| {flags} | {help_text} |")
    lines.append("")
    return lines


# Arguments whose help came back empty during this run. Populated by
# _render_arguments_table and checked before anything is written to disk.
_ARGS_MISSING_HELP: list[str] = []


def _render_arguments_table(params) -> list[str]:
    import click

    args = [p for p in params if isinstance(p, click.Argument)]
    if not args:
        return []

    lines = ["## Arguments", ""]
    lines.append("| Name | Description |")
    lines.append("| ---- | ----------- |")
    for arg in args:
        name = f"`{(arg.name or '').upper()}`"
        required = "**Required.** " if arg.required else ""
        type_hint = ""
        if hasattr(arg.type, "name") and arg.type.name not in ("text", "string"):
            type_hint = f" _{arg.type.name}_"
        raw_help = getattr(arg, "help", None) or ""
        if not raw_help.strip():
            _ARGS_MISSING_HELP.append(arg.name or "<unnamed>")
        help_text = clean_help_text(raw_help)
        help_text = help_text.replace("|", "\\|")
        lines.append(f"| {name} | {required}{help_text}{type_hint} |")
    lines.append("")
    return lines


def _render_commands_table(group, ctx) -> list[str]:
    import click

    if not isinstance(group, click.Group) or not group.list_commands(ctx):
        return []

    lines = ["## Commands", ""]
    lines.append("| Command | Description |")
    lines.append("| ------- | ----------- |")
    for sub_name, sub_cmd in _command_items(group, ctx):
        with click.Context(sub_cmd, info_name=sub_name, parent=ctx):
            desc = clean_help_text(sub_cmd.get_short_help_str(limit=80))
        desc = desc.replace("|", "\\|")
        lines.append(f"| [`{sub_name}`](./{sub_name}.md) | {desc} |")
    lines.append("")
    return lines


def _command_items(group, ctx, *, include_hidden: bool = False):
    """Honor explicit help ordering and alphabetize other command references."""
    names = group.list_commands(ctx)
    if not getattr(group, "help_order", None):
        names = sorted(names)
    for name in names:
        command = group.get_command(ctx, name)
        if command is not None and (include_hidden or not command.hidden):
            yield name, command


def _automation_items(cli, root_ctx):
    import click

    for group_name, group in _command_items(cli, root_ctx, include_hidden=True):
        if not isinstance(group, click.Group):
            continue
        with click.Context(group, info_name=group_name, parent=root_ctx) as ctx:
            for name, command in _command_items(group, ctx, include_hidden=True):
                if command.hidden:
                    yield group_name, ctx, name, command


def _render_subcommands_table(group, ctx, link_prefix: str = "") -> list[str]:
    """Like _render_commands_table but for sub-groups (no cross-page links)."""
    import click

    if not isinstance(group, click.Group) or not group.list_commands(ctx):
        return []

    lines = ["### Subcommands", ""]
    lines.append("| Command | Description |")
    lines.append("| ------- | ----------- |")
    for sub_name, sub_cmd in _command_items(group, ctx):
        with click.Context(sub_cmd, info_name=sub_name, parent=ctx):
            desc = clean_help_text(sub_cmd.get_short_help_str(limit=80))
        anchor = (link_prefix + sub_name).replace(" ", "-").lower()
        desc = desc.replace("|", "\\|")
        lines.append(f"| [`{sub_name}`](#{anchor}) | {desc} |")
    lines.append("")
    return lines


def _render_command_section(
    cmd, parent_ctx, full_name: str, depth: int, skip_opts: set[str] | None = None
) -> list[str]:
    """Recursively render a command as markdown sections (for within-page content)."""
    import click

    lines: list[str] = []
    heading = "#" * (depth + 1)

    with click.Context(cmd, info_name=full_name.split()[-1], parent=parent_ctx) as ctx:
        usage = _usage_string(ctx)
        desc = clean_help_text(cmd.help or "")

        lines += [f"{heading} `{full_name}`", ""]
        if desc:
            lines += [desc, ""]
        lines += ["```", f"csp {usage.split(' ', 1)[1] if ' ' in usage else usage}", "```", ""]

        lines += _render_arguments_table(cmd.params)
        lines += _render_options_table(cmd.params, skip_opts=skip_opts)

        if isinstance(cmd, click.Group):
            lines += _render_subcommands_table(cmd, ctx, link_prefix=full_name + " ")
            for sub_name, sub_cmd in _command_items(cmd, ctx):
                lines += _render_command_section(
                    sub_cmd, ctx, f"{full_name} {sub_name}", depth + 1, skip_opts=skip_opts
                )

    return lines


def build_cli_reference_pages() -> dict[str, str]:
    """Return a dict of filename -> markdown content for implementations/clients/cli/docs/commands/."""
    import click

    cli = _get_cli()
    if not isinstance(cli, click.Group):
        raise TypeError(f"Expected click.Group, got {type(cli)}")
    pages: dict[str, str] = {}

    # index.md: overview + commands table
    with click.Context(cli, info_name="csp") as root_ctx:
        usage = _usage_string(root_ctx)
        desc = clean_help_text(cli.help or "Craft Sharing Protocol CLI")
        commands_table = _render_commands_table(cli, root_ctx)

    index_title = "CLI command reference"
    index_lines = [
        "---",
        f'title: "{index_title}"',
        "sidebar_position: 1",
        "slug: /",
        "---",
        "",
        f"# {index_title}",
        "",
        "> Auto-generated from `csp --help`.",
        "",
        desc,
        "",
        "```",
        f"csp {usage.split(' ', 1)[1] if ' ' in usage else usage}",
        "```",
        "",
        *_render_options_table(cli.params),
        *commands_table,
    ]
    pages["index.md"] = "\n".join(index_lines)

    # Collect global option flags to suppress on subcommand pages
    global_opts = {*GLOBAL_VALUE_OPTIONS, *GLOBAL_FLAG_OPTIONS}

    # one page per top-level command (with all subcommands inline)
    with click.Context(cli, info_name="csp") as root_ctx:
        for cmd_name, cmd in _command_items(cli, root_ctx):
            cmd_lines = _render_command_section(cmd, root_ctx, f"csp {cmd_name}", depth=0, skip_opts=global_opts)
            # Promote the first heading to H1 (it starts at ##)
            if cmd_lines and cmd_lines[0].startswith("## "):
                cmd_lines[0] = "# " + cmd_lines[0][3:]
            page_lines = [
                "---",
                f'title: "csp {cmd_name}"',
                "---",
                "",
                *cmd_lines,
            ]
            if cmd_name == "telemetry":
                page_lines += [
                    "See [Analytics and telemetry hooks](automation.md) to record events and send telemetry batches.",
                    "",
                ]
            pages[f"{cmd_name}.md"] = "\n".join(page_lines)

        automation = [
            "---",
            'title: "Analytics and telemetry hooks"',
            "---",
            "",
            "# Analytics and telemetry hooks",
            "",
            "Record events and trigger telemetry delivery.",
            "",
        ]
        for group_name, ctx, name, command in _automation_items(cli, root_ctx):
            automation += _render_command_section(
                command, ctx, f"csp {group_name} {name}", depth=1, skip_opts=global_opts
            )
        pages["automation.md"] = "\n".join(automation)

    return pages


def _write_if_changed(path: Path, content: str) -> bool:
    if path.exists() and path.read_text() == content:
        return False
    path.write_text(content)
    print(f"Generated {path}")
    return True


def _write_pages(directory: Path, pages: dict[str, str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for path in directory.glob("*.md"):
        if path.name not in pages:
            path.unlink()
    for filename, content in pages.items():
        _write_if_changed(directory / filename, content)


def main() -> int:
    cli_ref_dir = Path(__file__).resolve().parents[1] / "docs" / "commands"
    pages = build_cli_reference_pages()

    # Every csp argument declares help. Empty help means the introspection
    # broke rather than that the docs changed, so refuse to write instead of
    # quietly replacing real descriptions with blank table cells.
    if _ARGS_MISSING_HELP:
        import importlib.metadata as _md

        print(
            "command reference: argument help is missing for "
            f"{len(_ARGS_MISSING_HELP)} argument(s): {', '.join(sorted(set(_ARGS_MISSING_HELP)))}\n"
            f"  typer={_md.version('typer')} click={_md.version('click')}\n"
            "  click >=8.5 stops exposing `help` on click.Argument. Check the\n"
            "  `click` ceiling in implementations/clients/cli/pyproject.toml.",
            file=sys.stderr,
        )
        return 1

    _write_pages(cli_ref_dir, pages)

    return 0


if __name__ == "__main__":
    sys.exit(main())
