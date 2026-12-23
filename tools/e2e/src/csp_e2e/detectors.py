"""Deterministic signals read from a finished session's result."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path

from csp_e2e.records import SessionResult

# Shell syntax ran_csp() reads through to find the commands a shell call ran.
_SHELLS = frozenset(("sh", "bash", "zsh"))
_PREFIXES = frozenset(("env", "command", "exec", "nohup", "time"))
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SEPARATORS = frozenset("();|&\n")
_UV_RUN_OPTIONS_WITH_VALUES = frozenset(
    ("--project", "--directory", "--with", "--python", "-p", "--package", "--from", "--env-file")
)


def ran_csp(result: SessionResult) -> bool:
    """Whether a shell call the agent made ran CSP.

    Each call is read as shell: it is split into commands at `;`, `&&`, `||`, `|`, `&`, parentheses and
    newlines, and each command is checked after its `VAR=value` and `env` prefixes, inside `sh -c` wrappers and
    after `uv run`. Mentions in arguments or quoted text don't count. A call that isn't valid shell is skipped.
    """
    return any(_runs_csp(command) for command in result.tool_inputs())


def _runs_csp(text: str) -> bool:
    try:
        commands = list(_commands(text))
    except ValueError:  # unbalanced quotes: the shell would not have run any of it
        return False
    return any(_invokes_csp(argv) for argv in commands)


def _commands(text: str) -> Iterator[list[str]]:
    """The argv of each simple command in *text*, split at shell control operators and newlines."""
    lexer = shlex.shlex(text.replace("\\\n", ""), posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"  # newlines separate commands, so they are punctuation here
    lexer.whitespace_split = True
    lexer.commenters = ""  # shlex would end a word at `#`, as in csp+file:///store#craft
    argv: list[str] = []
    for token in lexer:
        if token and set(token) <= _SEPARATORS:
            if argv:
                yield argv
            argv = []
        else:
            argv.append(token)
    if argv:
        yield argv


def _invokes_csp(argv: list[str]) -> bool:
    while argv and (_ASSIGNMENT.match(argv[0]) or argv[0] in _PREFIXES):
        argv = argv[1:]
        while argv and argv[0].startswith("-"):  # options of a prefix such as `env -i`
            argv = argv[1:]
    if not argv:
        return False
    name = Path(argv[0]).name
    if name == "csp":
        return True
    if name in _SHELLS:
        # `bash -c SCRIPT`, `zsh -lc SCRIPT`, `bash --login -c SCRIPT`: the script is the first non-option.
        index, runs_script = 1, False
        while index < len(argv) and argv[index].startswith("-") and argv[index] != "-":
            runs_script = runs_script or (not argv[index].startswith("--") and "c" in argv[index])
            index += 1
        return runs_script and index < len(argv) and _runs_csp(argv[index])
    if name == "uv" and argv[1:2] == ["run"]:
        rest = argv[2:]
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            if option in _UV_RUN_OPTIONS_WITH_VALUES and rest:
                rest.pop(0)
        return _invokes_csp(rest)
    return False
