"""Check active CLI examples against the shipped command tree."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import click
import pytest
import typer

ROOT = Path(__file__).resolve().parents[3]
GUIDES = [
    ROOT / path
    for path in (
        "README.md",
        "implementations/plugins/README.md",
        "implementations/plugins/csp/skills/connect/stores.md",
        "implementations/plugins/csp/skills/setup/init.md",
        "implementations/plugins/csp/skills/revise/SKILL.md",
        "implementations/plugins/csp/skills/revise/update.md",
        "implementations/plugins/csp/skills/revise/delete.md",
        "implementations/clients/cli/README.md",
        "implementations/clients/cli/docs/workspace/diagnose-missing-craft.md",
        "implementations/plugins/docs/get-started.md",
        "implementations/clients/cli/docs/workspace/set-up-your-auditor.md",
    )
]


def _examples(text: str) -> list[str]:
    if text.startswith("---\n"):
        text = text.split("\n---\n", 1)[1]
    text = text.replace("\\\n", " ")
    inline = re.findall(r"(?<!`)`(csp(?: [^`\n]*)?)`(?!`)", text)
    blocks = re.findall(
        r"^[ \t]*(`{3,})([^`\n]*)\n(.*?)^[ \t]*\1`*[ \t]*$",
        text,
        re.MULTILINE | re.DOTALL,
    )
    commands = [
        command
        for _, info, block in blocks
        if info.strip().partition(" ")[0] in ("", "bash", "sh", "shell", "text")
        for command in re.findall(r"^[ \t]*(csp(?: .*)?)$", block, re.MULTILINE)
    ]
    return inline + commands


def _check_command(example: str, root: click.Group) -> None:
    from csp.commands._startup import GLOBAL_FLAG_OPTIONS, GLOBAL_VALUE_OPTIONS

    ctx = click.Context(root, info_name="csp")
    command: click.Command = root
    globals_ = {
        name: param
        for param in root.get_params(ctx)
        if isinstance(param, click.Option)
        for name in param.opts
        if name in (*GLOBAL_FLAG_OPTIONS, *GLOBAL_VALUE_OPTIONS)
    }
    tokens = shlex.split(example)[1:]
    while tokens:
        token = tokens.pop(0).strip("[]")
        if token in ("&&", "|", ";") or token.startswith("#"):
            break
        if token.startswith("--"):
            name = token.split("=", 1)[0]
            options = {
                name: param
                for param in command.get_params(ctx)
                if isinstance(param, click.Option)
                for name in (*param.opts, *param.secondary_opts)
            }
            option = options.get(name, globals_.get(name))
            assert option is not None, f"Unknown option {name}: {example}"
            if not option.is_flag and "=" not in token and tokens:
                tokens.pop(0)
        elif isinstance(command, click.Group) and command.list_commands(ctx):
            if token.startswith("<") or token.isupper():
                break
            try:
                _, child, _ = command.resolve_command(ctx, [token])
            except click.UsageError as exc:
                raise AssertionError(f"Unknown command: {example}") from exc
            assert child is not None, f"Unknown command {ctx.command_path} {token}: {example}"
            command = child
            ctx = click.Context(child, info_name=token, parent=ctx)


@pytest.fixture
def cli() -> click.Group:
    from csp.cli import app

    command = typer.main.get_command(app)
    assert isinstance(command, click.Group)
    return command


@pytest.mark.parametrize("path", GUIDES, ids=lambda path: str(path.relative_to(ROOT)))
def test_active_guidance_uses_supported_cli_commands(path: Path, cli: click.Group) -> None:
    for example in _examples(path.read_text()):
        _check_command(example, cli)


@pytest.mark.parametrize(
    "example",
    [
        "csp not-a-command",
        "csp craft not-a-command",
        "csp status --not-a-flag",
        "csp craft search --not-a-flag",
        "csp crafts",
        "csp stores",
        "csp profile",
    ],
)
def test_guidance_check_rejects_unknown_commands_and_options(example: str, cli: click.Group) -> None:
    with pytest.raises(AssertionError, match="Unknown"):
        _check_command(example, cli)


@pytest.mark.parametrize("indent", ["", "  ", "\t"])
def test_examples_include_indented_commands(indent: str) -> None:
    assert _examples(f"```bash\n{indent}csp craft search --not-a-flag\n```") == ["csp craft search --not-a-flag"]


def test_examples_find_shell_commands_after_an_agent_transcript() -> None:
    transcript = """\
```user
❯ /csp:setup
```

```agent
⏺ Your workspace is ready.
```

```sh
csp init workspace --check
```
"""

    assert _examples(transcript) == ["csp init workspace --check"]
