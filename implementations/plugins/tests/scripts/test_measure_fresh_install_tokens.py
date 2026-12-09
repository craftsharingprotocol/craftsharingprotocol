"""Tests for scripts/measure_fresh_install_tokens.py.

The script publishes implementations/plugins/docs/plugin-settings/token-usage.md and
implementations/plugins/docs/plugin-settings/token_usage_context.txt, and .githooks/pre-push then requires
those to match what is committed. So the property under test throughout is:
when a measurement cannot be trusted, exit non-zero and leave both artifacts
byte-for-byte alone.

It lives in this project rather than beside the script because what it drives
is implementations/plugins/csp/hooks/session_start.sh's SessionStart contract, and
because this project already provides `csp` as an editable install -- which is
what the script resolves its CLI from (Path(sys.prefix)/"bin"). Invoked with
this venv's interpreter, so no `uv run` is needed.

Hooks are stubbed rather than real: each test needs a specific wire-level
answer (a timeout, a bad exit code, the valid-but-empty envelope), and only a
stub can produce those on demand.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "measure_fresh_install_tokens.py"

# The exact envelope session_start.sh emits when `csp` is not on PATH: valid
# JSON, empty additionalContext, exit 0. Indistinguishable from a real
# zero-token injection by exit code alone, which is how the zero used to get
# published.
CSP_ABSENT_ENVELOPE = (
    '{"systemMessage":"csp plugin: installed, initialization needed: run /csp:setup",'
    '"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":""}}'
)

GOOD_CONTEXT = "[CSP (Craft Sharing Protocol)]\nManages this workspace's library of reusable techniques."

SENTINEL_DOC = "SENTINEL DOC - must not be overwritten\n"
SENTINEL_CTX = "SENTINEL CONTEXT - must not be overwritten\n"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None or not (Path(sys.prefix) / "bin" / "csp").exists(),
    reason="needs `jq` on PATH and `csp` installed in this venv",
)


def write_hook(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


def write_envelope_hook(path: Path, context: str, *, before: str = "") -> None:
    """A hook that emits a well-formed SessionStart envelope carrying `context`.

    The payload goes to a sibling file which the hook cats, so arbitrary
    context text (quotes, newlines, apostrophes) cannot break the stub's own
    shell quoting.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = path.parent / f"{path.stem}.envelope.json"
    payload.write_text(
        json.dumps(
            {
                "systemMessage": "ok",
                "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context},
            }
        )
    )
    write_hook(path, f'cat >/dev/null\n{before}cat "{payload}"')


@pytest.fixture
def plugin_root(tmp_path: Path) -> Path:
    """A stub plugin root with both hooks succeeding and injecting context."""
    root = tmp_path / "plugin"
    write_envelope_hook(root / "hooks" / "session_start.sh", GOOD_CONTEXT)
    write_hook(root / "hooks" / "check_latest_release.sh", "cat >/dev/null; exit 0")
    (root / "prompts").mkdir()
    (root / "prompts" / "craft-hint-reminder.md").write_text("Any new craft hint from this turn?\n")
    return root


@pytest.fixture
def artifacts(tmp_path: Path) -> tuple[Path, Path]:
    """Sentinel stand-ins for the two published files."""
    doc = tmp_path / "token-usage.md"
    ctx = tmp_path / "fresh-install-context.txt"
    doc.write_text(SENTINEL_DOC)
    ctx.write_text(SENTINEL_CTX)
    return doc, ctx


def run_script(plugin_root: Path, doc: Path, ctx: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--plugin-root",
            str(plugin_root),
            "--write",
            str(doc),
            "--write-context",
            str(ctx),
            *extra,
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env={**os.environ, "CSP_WORKSPACE": ""},
        timeout=300,
    )


def assert_artifacts_untouched(doc: Path, ctx: Path) -> None:
    assert doc.read_text() == SENTINEL_DOC, "token-usage.md was overwritten by a failed measurement"
    assert ctx.read_text() == SENTINEL_CTX, "fresh-install-context.txt was overwritten by a failed measurement"


def test_good_run_publishes_both_artifacts(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 0, result.stderr
    assert "Manages this workspace's library" in ctx.read_text()
    assert "tokens, counted with" in doc.read_text()
    assert "~0 tokens" not in doc.read_text()
    assert "## Craft Hint Reminder" in doc.read_text()
    assert "Any new craft hint from this turn?" in doc.read_text()


def test_missing_stop_prompt_fails_and_publishes_nothing(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    (plugin_root / "prompts" / "craft-hint-reminder.md").unlink()
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "craft-hint-reminder.md" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_csp_absent_envelope_is_rejected(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    """The regression test for #629.

    A valid envelope, an empty context and exit 0. Nothing about the exit code
    marks this as a failure, so only the "session_start.sh always injects on a
    fresh install" invariant can catch it.
    """
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "session_start.sh", f"cat >/dev/null; printf '{CSP_ABSENT_ENVELOPE}'")
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "injected no context" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_timeout_fails_and_publishes_nothing(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "session_start.sh", "cat >/dev/null; sleep 60")
    # --retries 0 keeps this to a single short wait. The index build has its own
    # budget (INDEX_BUILD_TIMEOUT), so a small --timeout here cannot be mistaken
    # for that step timing out.
    result = run_script(plugin_root, doc, ctx, "--timeout", "2", "--retries", "0")
    assert result.returncode == 1
    assert "session_start.sh timed out after 2s" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_timeout_is_retried_before_failing(plugin_root: Path, artifacts: tuple[Path, Path], tmp_path: Path) -> None:
    """Ordinary slowness must self-heal rather than fail the push.

    The stub is slow on its first invocation and fast afterwards, which is how
    a cold environment behaves: the first attempt is what warms it.
    """
    doc, ctx = artifacts
    marker = tmp_path / "attempted"
    write_envelope_hook(
        plugin_root / "hooks" / "session_start.sh",
        GOOD_CONTEXT,
        before=f'if [ ! -f "{marker}" ]; then touch "{marker}"; sleep 60; fi\n',
    )
    result = run_script(plugin_root, doc, ctx, "--timeout", "2", "--retries", "1")
    assert result.returncode == 0, result.stderr
    assert marker.exists(), "the slow first attempt never ran"
    assert "Manages this workspace's library" in ctx.read_text()


def test_nonzero_exit_fails_and_publishes_nothing(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "session_start.sh", "cat >/dev/null; echo 'csp exploded' >&2; exit 3")
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "exited 3" in result.stderr
    assert "csp exploded" in result.stderr, "the failing hook's stderr must reach the developer"
    assert_artifacts_untouched(doc, ctx)


def test_unparseable_stdout_fails_and_publishes_nothing(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "session_start.sh", "cat >/dev/null; echo 'not json at all'")
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "not the SessionStart JSON envelope" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_wrong_event_envelope_fails(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    write_hook(
        plugin_root / "hooks" / "session_start.sh",
        'cat >/dev/null; printf \'{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"x"}}\'',
    )
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "non-SessionStart envelope" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_empty_stdout_from_required_hook_fails(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "session_start.sh", "cat >/dev/null; exit 0")
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 1
    assert "injected no context" in result.stderr
    assert_artifacts_untouched(doc, ctx)


def test_optional_hook_failure_is_tolerated(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    """check_latest_release.sh is network-dependent by design, so an offline
    machine must not fail the push."""
    doc, ctx = artifacts
    write_hook(plugin_root / "hooks" / "check_latest_release.sh", "cat >/dev/null; echo 'offline' >&2; exit 7")
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 0, result.stderr
    assert "Manages this workspace's library" in ctx.read_text()


def test_optional_hook_empty_output_is_normal(plugin_root: Path, artifacts: tuple[Path, Path]) -> None:
    """A dev checkout's check_latest_release.sh exits 0 with no envelope. That
    is its documented behaviour, so it must not be reported as a problem."""
    doc, ctx = artifacts
    result = run_script(plugin_root, doc, ctx)
    assert result.returncode == 0, result.stderr
    assert "not measured" not in result.stdout
