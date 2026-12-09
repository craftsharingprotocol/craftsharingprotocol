"""Startup-time resolution of CLI environment and argv flags.

Pure helpers that read the output mode, CSP workspace, and debug flag from an
explicit argv/environ. Kept separate from :mod:`csp.output` so environment
resolution is one concern (here) and output formatting is another (there).
Every function takes its inputs as arguments — nothing reads process globals —
so they are unit-testable without mutating ``sys.argv`` or ``os.environ``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from csp.workspace.root import default_root

RICH = "rich"
PLAIN = "plain"
JSON = "json"
VALID_MODES = frozenset({RICH, PLAIN, JSON})
GLOBAL_VALUE_OPTIONS = ("--output", "--workspace")
GLOBAL_FLAG_OPTIONS = ("--debug",)
INVOCATION_ARGS_KEY = "csp.invocation_args"


def preserves_workspace(args: Sequence[str]) -> bool:
    """Whether the invocation must leave workspace bytes untouched, including CLI bookkeeping.

    That covers ``init plugin`` and the ``--check`` dry runs of ``init workspace`` and
    ``workspace upgrade``. ``workspace upgrade`` takes no option values, so a literal
    ``--check`` there is always the flag.
    """
    clean = strip_global_argv(args)
    while clean:
        if clean[0] == "--user-uri":
            clean = clean[2:]
        elif clean[0].startswith("--user-uri="):
            clean = clean[1:]
        else:
            break
    dry_run = clean[:2] in (["init", "workspace"], ["workspace", "upgrade"]) and "--check" in clean[2:]
    return clean[:2] == ["init", "plugin"] or dry_run


def invocation_preserves_workspace(meta: Mapping[str, object], fallback: Sequence[str]) -> bool:
    """Apply :func:`preserves_workspace` to the arguments Click parsed for this invocation.

    ``fallback`` covers a context that never went through the root group.
    """
    args = meta.get(INVOCATION_ARGS_KEY)
    return preserves_workspace(args if isinstance(args, list) else fallback)


def resolve_mode(args: Sequence[str], environ: Mapping[str, str]) -> str:
    """Resolve the output mode from ``--output`` then ``CSP_OUTPUT``.

    Falls back to :data:`RICH`. The CLI flag wins per the repo's config
    precedence (CLI flag > env var > config file > default).
    """
    for i, arg in enumerate(args):
        if arg == "--output" and i + 1 < len(args) and args[i + 1] in VALID_MODES:
            return args[i + 1]
        if arg.startswith("--output="):
            val = arg.split("=", 1)[1]
            if val in VALID_MODES:
                return val

    env = environ.get("CSP_OUTPUT", "").lower()
    if env in VALID_MODES:
        return env

    return RICH


def resolve_workspace_override(args: Sequence[str]) -> Path | None:
    """Return the ``--workspace`` flag value, or ``None`` if not given."""
    for i, arg in enumerate(args):
        if arg == "--workspace" and i + 1 < len(args):
            return Path(args[i + 1])
        if arg.startswith("--workspace="):
            return Path(arg.split("=", 1)[1])
    return None


def resolve_workspace(override: Path | None, environ: Mapping[str, str]) -> Path:
    """Resolve the CSP workspace: ``--workspace`` flag > ``$CSP_WORKSPACE`` > ``~/.csp``."""
    return override or Path(environ.get("CSP_WORKSPACE", str(default_root())))


def debug_requested(args: Sequence[str]) -> bool:
    """Return ``True`` if ``--debug`` appears anywhere in *args*."""
    return "--debug" in args


def strip_global_argv(args: Sequence[str]) -> list[str]:
    """Return *args* with ``--output``, ``--debug``, and ``--workspace`` removed.

    These globals are pre-detected by the resolvers above; stripping them means
    Click leaf commands never see them, so they work at any position without
    being declared on every individual command.
    """
    clean: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in GLOBAL_VALUE_OPTIONS and i + 1 < len(args):
            i += 2
        elif arg.startswith(tuple(f"{name}=" for name in GLOBAL_VALUE_OPTIONS)):
            i += 1
        elif arg in GLOBAL_FLAG_OPTIONS:
            i += 1
        else:
            clean.append(arg)
            i += 1
    return clean
