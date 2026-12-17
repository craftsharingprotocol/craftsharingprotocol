#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tiktoken>=0.12.0",
#   "csp",
# ]
#
# [tool.uv.sources]
# csp = { path = "../implementations/clients/cli", editable = true }
# ///
"""
Measure how many tokens CSP injects into a new user's session after install.

Simulates a freshly-completed install -- /csp:setup has finished but the user
has no crafts yet -- by pointing CSP_WORKSPACE at an empty temp dir
and running the real SessionStart hooks against it, exactly as Claude
Code would on session start.

Counts tokens in each hook's `hookSpecificOutput.additionalContext` -- the
field actually added to Claude's context (see
implementations/plugins/csp/hooks/session_start.sh) -- since that's what a session
actually pays for, not the plugin's on-disk footprint.

`sync_cli_version.sh` is skipped: it never emits hookSpecificOutput (pure
self-heal side effect), and running it for real would trigger a live CLI
reinstall on a version mismatch.

Every `csp` invocation here (this script's own, and the ones the hook
scripts make internally) is pinned to *this checkout's* csp-cli via the
`csp` path dependency declared above and a PATH that puts it first --
never whatever a stale `uv tool install`ed copy on the ambient PATH
resolves to. See `local_csp_bin_dir()` below and
`implementations/plugins/tests/conftest.py`'s `real_csp` fixture, which exists for
exactly the same reason.

Usage:
  ./scripts/measure_fresh_install_tokens.py
  ./scripts/measure_fresh_install_tokens.py --plugin-root /path/to/implementations/plugins/csp
  ./scripts/measure_fresh_install_tokens.py --verbose
  make token-usage   # regenerates the checked-in doc and raw context dump

Why this never reports zero
---------------------------
`--write` publishes to files that `.githooks/pre-push` then requires to match
what is committed, so a wrong answer here does not stay local: the hook tells
the developer to commit it. That makes "I could not obtain a measurement" and
"the measurement is zero" two things this script must never conflate.

Every step that can fail therefore raises `MeasurementFailed` rather than
returning an empty value, and every write happens only after all measurements
have succeeded. There is deliberately no code path that can render a zero, so
a failure leaves the committed artifacts untouched.

Two of the failure modes look like success and are worth naming, because a
plain exit-code check misses both:

- `session_start.sh` answers a missing `csp` with a *valid* SessionStart
  envelope, an empty `additionalContext`, and exit 0 (it is the expected state
  before first-time init). Identical on the wire to a real zero-token
  injection, so the only thing that separates them is that this hook always
  injects on a fresh install -- hence `REQUIRED_HOOKS` below.
- A per-hook timeout is ordinary slowness, not breakage. It is retried once
  rather than being either published as a zero or turned into a failed push.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple


def count_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        # pyrefly: ignore [missing-import]
        import tiktoken

        encoding = tiktoken.get_encoding("o200k_base")
        return len(encoding.encode(text))
    except ImportError:
        return int(len(text.split()) * 1.3)


def local_csp_bin_dir() -> Path:
    """Directory holding the `csp` console script from *this script's own*
    uv-managed environment -- built from the path dependency on ../implementations/clients/cli
    declared in this file's inline script metadata. Prepend this to PATH for
    every subprocess spawned below (including the hook scripts, which shell
    out to `csp` internally) so none of them can silently fall back to a
    stale `uv tool install`ed copy sitting earlier on the ambient PATH.
    """
    bin_dir = Path(sys.prefix) / "bin"
    if not (bin_dir / "csp").exists():
        print(f"error: csp console script not found at {bin_dir / 'csp'}", file=sys.stderr)
        print(
            "This script declares csp as a path dependency on ../implementations/clients/cli -- run it via `uv run`.",
            file=sys.stderr,
        )
        sys.exit(1)
    return bin_dir


def find_plugin_root(repo_root: Path, override: str | None) -> tuple[Path, bool]:
    """Return (plugin_root, is_dev_checkout)."""
    if override:
        return Path(override).resolve(), False

    cache_root = Path.home() / ".claude" / "plugins" / "cache" / "craft-sharing-protocol" / "csp"
    if cache_root.is_dir():
        versions = sorted(
            (p for p in cache_root.iterdir() if p.is_dir()),
            key=lambda p: [int(x) if x.isdigit() else x for x in p.name.replace(".", " ").split()],
        )
        if versions:
            return versions[-1], False

    dev_root = repo_root / "implementations/plugins/csp"
    return dev_root, True


def stderr_tail(stderr: str, limit: int = 800) -> str:
    text = (stderr or "").strip()
    if not text:
        return "(no stderr)"
    return text if len(text) <= limit else "..." + text[-limit:]


class MeasurementFailed(Exception):
    """A measurement could not be obtained, so nothing may be published.

    `fix` is carried separately from `detail` because the failure families need
    opposite responses. A timeout that survived its retry means the machine is
    slow, so raising --timeout or rerunning is the answer. A non-zero exit or a
    malformed envelope means something is broken, and rerunning only hides it.
    """

    def __init__(self, what: str, detail: str, fix: str) -> None:
        self.what = what
        self.detail = detail
        self.fix = fix
        super().__init__(f"{what} {detail}")


class HookOutput(NamedTuple):
    context: str
    system_message: str


def hook_env(workspace: Path, csp_bin_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["CSP_WORKSPACE"] = str(workspace)
    env["PATH"] = f"{csp_bin_dir}{os.pathsep}{env.get('PATH', '')}"
    return env


def seed_sync_cache(workspace: Path) -> None:
    """Pre-seed the craft-sync cache so session_start.sh skips its network sync.

    The hook runs `timeout 10 csp craft sync --quiet` whenever
    $CSP_WORKSPACE/.cache/sync_status.json is absent or older than its 24h TTL.
    A fresh temp workspace never has one, so without this every measurement
    makes a live network call whose cost is bounded only by that 10s cap -- on
    top of the six other `csp` invocations the hook makes in sequence. That was
    the dominant source of run-to-run variance, and it is pure noise: the
    simulated fresh install has no subscribed stores, so a real sync has
    nothing to report and adds no tokens either way.

    Seeding a current-timestamp entry with an explicitly empty report
    reproduces that same outcome (the hook's SYNC_OUTPUT stays empty, so the
    token total is unchanged) while making the measurement independent of the
    network. Deterministic and offline-safe is worth more here than exercising
    a sync whose only possible contribution is latency.
    """
    cache = workspace / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "sync_status.json").write_text(
        json.dumps({"ts": int(time.time()), "report": {"recalled": [], "updates": []}})
    )


def run_step(
    cmd: list[str],
    *,
    label: str,
    env: dict[str, str],
    timeout: int,
    retries: int,
    stdin: str | None = None,
) -> subprocess.CompletedProcess:
    """Run one measurement subprocess, retrying only on timeout.

    A timeout is the single transient failure mode here: the usual cause is a
    cold uv environment or a loaded machine, and the first attempt is itself
    what warms it, so a retry normally succeeds in a fraction of the time. That
    adapts to the machine instead of guessing at it, which is what lets the
    default timeout stay a modest hang guard rather than a padded estimate.

    A non-zero exit is never retried. It is deterministic, so retrying would
    only slow down the report of a real breakage.
    """
    for attempt in range(retries + 1):
        try:
            return subprocess.run(  # noqa: S603
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                input=stdin,
            )
        except subprocess.TimeoutExpired as exc:
            if attempt == retries:
                raise MeasurementFailed(
                    label,
                    f"timed out after {timeout}s, {retries + 1} attempts",
                    "It did not finish; it was not reported as broken. Rerun, or pass --timeout"
                    f" above {timeout}s. Each `csp` invocation is slow on a cold uv environment"
                    " or a loaded machine.",
                ) from exc
    raise AssertionError("unreachable: the loop either returns or raises")  # pragma: no cover


def sanitize(text: str, workspace: Path) -> str:
    """Collapse the simulated temp workspace back to `~/.csp`.

    A real install's CSP_WORKSPACE defaults to $HOME/.csp, and csp-cli's own
    display formatting shows that as `~/.csp`. Our simulated workspace lives in a temp dir
    instead (never $HOME/.csp), so csp-cli prints it as a raw absolute path.
    Without this, the measured token count would be inflated by that path's
    length, and the checked-in doc/context dump would differ on every
    machine and every run purely from the temp path's randomness.
    """
    return text.replace(str(workspace), "~/.csp")


def run_hook(
    script: Path,
    workspace: Path,
    plugin_root: Path,
    csp_bin_dir: Path,
    timeout: int,
    retries: int = 1,
) -> HookOutput:
    """Run one SessionStart hook and return what it injected.

    Raises MeasurementFailed for every way the invocation can go wrong. The old
    version returned `{}` for a timeout, for empty stdout and for unparseable
    stdout, and never looked at the return code at all -- so a broken or merely
    slow `csp` was indistinguishable from a hook that legitimately injects
    nothing, and the renderers wrote that zero to disk.

    A timeout is retried by run_step(), because it is the one transient failure
    here. See that function for why a retry beats a larger fixed budget.
    """
    payload = json.dumps(
        {
            "session_id": "fresh-install-measure",
            "cwd": str(workspace),
            "transcript_path": "/dev/null",
            "hook_event_name": "SessionStart",
        }
    )
    env = hook_env(workspace, csp_bin_dir)
    env["CLAUDE_PLUGIN_ROOT"] = str(plugin_root)

    result = run_step(
        ["bash", str(script)],
        label=script.name,
        env=env,
        timeout=timeout,
        retries=retries,
        stdin=payload,
    )
    if result.returncode != 0:
        raise MeasurementFailed(
            script.name,
            f"exited {result.returncode}\n  stderr: {stderr_tail(result.stderr)}",
            "The hook, or a `csp` call it makes, is failing outright. The exit code and stderr above are the cause.",
        )

    out = result.stdout.strip()
    if not out:
        # A clean exit with no envelope is how check_latest_release.sh reports
        # "nothing to say" on a dev checkout, so it is a legitimate empty
        # result rather than an error. For a hook that must inject, the
        # REQUIRED_HOOKS check in _measure() turns this into a failure.
        return HookOutput("", "")
    try:
        envelope = json.loads(out)
    except json.JSONDecodeError as exc:
        raise MeasurementFailed(
            script.name,
            f"emitted stdout that is not the SessionStart JSON envelope ({exc})\n  stdout: {out[:400]}",
            "Something wrote stray output to the hook's stdout.",
        ) from exc

    specific = envelope.get("hookSpecificOutput") or {}
    if specific.get("hookEventName") != "SessionStart":
        raise MeasurementFailed(
            script.name,
            f"returned a non-SessionStart envelope: hookEventName={specific.get('hookEventName')!r}",
            "The hook is not answering the event it was handed.",
        )
    return HookOutput(specific.get("additionalContext") or "", envelope.get("systemMessage") or "")


_CONTEXT_HEADER = """# Generated by scripts/measure_fresh_install_tokens.py; do not hand-edit.
# Regenerate: `make token-usage`.
#
# The exact `additionalContext` text CSP's SessionStart hooks inject right
# after a new user finishes /csp:setup, before they have any crafts (empty
# CSP_WORKSPACE). Everything below the
# divider is copied verbatim, unmodified.
# ------------------------------------------------------------------------
"""


def render_context_file(combined: str) -> str:
    """Render the raw dump. There is deliberately no empty case: an empty
    measurement is a failure, and the `(nothing injected)` placeholder this used
    to fall back to is exactly what got published over the real content."""
    if not combined.strip():
        raise MeasurementFailed(
            "the combined injected context",
            "is empty",
            "Nothing measurable was captured, so there is nothing to publish.",
        )
    return _CONTEXT_HEADER + combined


def read_stop_prompt(plugin_root: Path) -> str:
    """The text craft_hint_reminder.sh injects after each response.

    Read from the same prompts/ file the hook cats, so the doc cannot drift from
    what the hook sends. A missing or empty file is a failed measurement.
    """
    path = plugin_root / "prompts" / "craft-hint-reminder.md"
    if not path.is_file() or not path.read_text().strip():
        raise MeasurementFailed(
            "prompts/craft-hint-reminder.md",
            f"is missing or empty under plugin root {plugin_root}",
            "craft_hint_reminder.sh injects this file after every response, so there is nothing to measure without it.",
        )
    return path.read_text().strip()


def render_doc(total_tokens: int, context_path: Path, stop_prompt: str) -> str:
    """Build the doc's embedded code block from the checked-in context file, not
    from a value held in memory -- so the doc and the raw dump can't drift from
    each other even if this function's caller changes."""
    raw = context_path.read_text()
    body = raw.split(_CONTEXT_HEADER, 1)[-1].rstrip("\n")
    if not body.strip() or total_tokens <= 0:
        raise MeasurementFailed(
            "the token-usage doc",
            f"would report {total_tokens} tokens with a {'empty' if not body.strip() else 'non-empty'} body",
            "Refusing to render a zero measurement as if it were real.",
        )
    return f"""---
title: Token Usage
sidebar_position: 3
---
# Token Usage

## Fresh Install

<!-- Generated by scripts/measure_fresh_install_tokens.py; do not hand-edit.
     Regenerate: `make token-usage`. -->

*~{total_tokens} tokens, counted with `tiktoken`'s `o200k_base` encoding.*

When the CSP plugin is installed and activated, CSP uses a Claude Code
`SessionStart` hook to add the information it needs to function well during
your session: craft discovery and the craft hint.

Here is that content on a fresh install, before you've saved or imported any crafts:

```text showLineNumbers
{body}
```

## Craft Hint Reminder

<!-- Generated by scripts/measure_fresh_install_tokens.py; do not hand-edit.
     Regenerate: `make token-usage`. -->

*~{count_tokens(stop_prompt)} tokens of added text per response when enabled, counted with `tiktoken`'s `o200k_base` encoding. This excludes the extra model call.*

The craft hint reminder is a Claude Code `Stop` hook that reminds Claude to
check for a new craft hint after each response. It is **off by default**.
The criteria and format were already given by the `SessionStart` hook above,
so the reminder text itself is small. The cost is the extra turn it forces:
Claude Code treats the reminder as a reason to continue, so every response
without a hint is followed by a second model call. In one benchmark that
switched the whole plugin on and off, input tokens roughly doubled on a short
turn (mostly cache reads) and each turn took a few seconds longer. That
comparison did not isolate the reminder, so treat the figures as indicative.
When there is nothing to hint, Claude replies with a single `⬡`.

Turn it on with `csp config set plugin.craft_hint_reminder.enabled true`.
The session-start hint works without it.

The text lives in `implementations/plugins/csp/prompts/craft-hint-reminder.md`:

```text
{stop_prompt}
```
"""


def _measure() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--plugin-root",
        help="Plugin root to test (default: installed marketplace cache, else this repo's implementations/plugins/csp)",
    )
    # A hang guard, not a latency budget. The hook shells out to `csp` six
    # times in sequence (roughly 0.4-0.9s each on a warm machine, so ~4s all
    # in) once seed_sync_cache() has taken its 10s network sync out of the
    # path. 30s leaves generous headroom for a cold uv environment or a loaded
    # machine while staying small enough that a genuinely hung hook is caught
    # promptly, and a timeout is retried once rather than being fatal on the
    # first attempt. A broken `csp` exits non-zero in well under a second and
    # is caught by the return-code check instead of by waiting.
    parser.add_argument("--timeout", type=int, default=30, help="Per-hook timeout in seconds (default: 30)")
    parser.add_argument(
        "--retries",
        type=int,
        default=1,
        help="Times to retry a step that timed out (default: 1). Only timeouts are retried.",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="Print the actual injected context text")
    parser.add_argument("--write", help="Also write a compact markdown report to this path")
    parser.add_argument("--write-context", help="Also write the exact verbatim injected text to this path")
    args = parser.parse_args()

    if args.write and not args.write_context:
        print(
            "error: --write requires --write-context (the doc's embedded block is read back from it)", file=sys.stderr
        )
        return 1

    csp_bin_dir = local_csp_bin_dir()
    if not shutil.which("jq"):
        print("error: `jq` not found on PATH -- required by the hooks themselves", file=sys.stderr)
        return 1

    repo_root = Path(
        subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    plugin_root, is_dev = find_plugin_root(repo_root, args.plugin_root)
    if not (plugin_root / "hooks" / "session_start.sh").is_file():
        print(f"error: no hooks/session_start.sh under plugin root {plugin_root}", file=sys.stderr)
        return 1

    print(f"Plugin root: {plugin_root}{' (dev checkout)' if is_dev else ''}")
    if is_dev:
        print("Note: dev checkouts resolve to the 'dev' release channel, so check_latest_release.sh")
        print("      always skips its update check here (0 tokens). Pass --plugin-root pointed at an")
        print("      installed marketplace cache (~/.claude/plugins/cache/craft-sharing-protocol/csp/<ver>)")
        print("      to measure that hook for real (still network-dependent -- 0 if unreachable).")
    print()

    # A hook whose injected context is load-bearing. session_start.sh always
    # injects on a fresh install (at minimum the `[CSP (Craft Sharing
    # Protocol)]` header plus the craft/discover hints), so an empty result
    # from it is a broken measurement and never a real zero. This is the only
    # check that catches the hook's `command -v csp` branch, which answers a
    # missing `csp` with a valid envelope, an empty context and exit 0.
    #
    # check_latest_release.sh stays tolerant by design: it is network-dependent
    # and documented above as 0 tokens whenever the release check cannot run
    # (offline, or a dev checkout's channel), so an offline machine must not
    # fail the push.
    REQUIRED_HOOKS = {"session_start.sh"}

    hooks = [
        ("session_start.sh", plugin_root / "hooks" / "session_start.sh"),
        ("check_latest_release.sh", plugin_root / "hooks" / "check_latest_release.sh"),
    ]

    with tempfile.TemporaryDirectory(prefix="csp-fresh-install-") as tmp:
        workspace = Path(tmp) / ".csp"
        workspace.mkdir(parents=True, exist_ok=True)
        seed_sync_cache(workspace)

        rows = []
        contexts = []
        for name, script in hooks:
            # run_hook is strict for everyone; whether a failure is fatal is
            # decided here, in one place, so the required/tolerant policy is
            # readable in a single spot rather than threaded through it.
            try:
                output = run_hook(script, workspace, plugin_root, csp_bin_dir, args.timeout, args.retries)
            except MeasurementFailed as failure:
                if name in REQUIRED_HOOKS:
                    raise
                output = HookOutput("", f"(not measured: {failure.detail.splitlines()[0]})")
            ctx = sanitize(output.context, workspace)
            if name in REQUIRED_HOOKS and not ctx.strip():
                raise MeasurementFailed(
                    name,
                    f"ran cleanly but injected no context (systemMessage: {output.system_message!r})",
                    "This hook always injects context on a fresh install, so an empty result is"
                    " never legitimate. The usual cause is `csp` not being resolvable from the"
                    " PATH handed to the hook, which it reports as a clean 'initialization"
                    " needed' envelope rather than as an error.",
                )
            tokens = count_tokens(ctx)
            rows.append((name, tokens, len(ctx), output.system_message))
            if ctx:
                contexts.append(ctx)
        rows.append(
            (
                "sync_cli_version.sh",
                0,
                0,
                "(skipped: never emits additionalContext; self-heals live CLI installs as a side effect)",
            )
        )

        combined = "\n\n".join(contexts)
        total_tokens = count_tokens(combined)

        print(f"{'hook':<28} {'tokens':>8} {'chars':>8}   note")
        print("-" * 70)
        for name, tokens, chars, note in rows:
            note_str = note if not note or note.startswith("(") else f'systemMessage: "{note}"'
            print(f"{name:<28} {tokens:>8} {chars:>8}   {note_str}")
        print("-" * 70)
        print(f"{'TOTAL (additionalContext)':<28} {total_tokens:>8}")
        print()
        print("This is what a new user gets added to their session's context by CSP's")
        print("SessionStart hooks right after /csp:setup, before they have any crafts.")

        if args.verbose:
            print()
            print("=" * 70)
            print("Injected context:")
            print("=" * 70)
            print(combined if combined else "(none)")

        # Checked before the first write rather than inside the renderers alone.
        # render_doc() reads the context file back off disk (deliberately, so
        # the doc and the dump cannot drift), which means a failure discovered
        # there would already have overwritten the dump. Validating here keeps
        # the pair all-or-nothing; the renderers keep their own guards as a
        # backstop for direct callers.
        stop_prompt = read_stop_prompt(plugin_root) if args.write else ""

        if (args.write or args.write_context) and (not combined.strip() or total_tokens <= 0):
            raise MeasurementFailed(
                "the measurement",
                f"came to {total_tokens} tokens from {len(combined)} chars",
                "Nothing measurable was captured, so both artifacts are left as they are.",
            )

        if args.write_context:
            context_path = Path(args.write_context)
            context_path.parent.mkdir(parents=True, exist_ok=True)
            context_path.write_text(render_context_file(combined))
            print(f"\nWrote {context_path}")

        if args.write:
            write_path = Path(args.write)
            write_path.parent.mkdir(parents=True, exist_ok=True)
            write_path.write_text(render_doc(total_tokens, Path(args.write_context), stop_prompt))
            print(f"Wrote {write_path}")

    return 0


def main() -> int:
    try:
        return _measure()
    except MeasurementFailed as failure:
        print(f"error: {failure.what} {failure.detail}", file=sys.stderr)
        print(failure.fix, file=sys.stderr)
        print(
            "Refusing to write the token-usage doc or the raw context dump. The committed"
            " measurement stays as it is rather than being overwritten with a zero.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
