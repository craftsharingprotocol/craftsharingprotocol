"""Devin CLI capability gaps relative to Claude Code, cheap to check.

Unlike test_devin_live.py, none of these need a real session -- just
`devin --help` (or `devin help <subcommand>`) -- so they aren't marked
`live` and run in the normal fast suite. Each xfail asserts the *fixed*
state (the capability exists), which is false today; once Devin adds it,
the assertion flips to XPASS, which is the signal to actually use it and
drop the workaround each one names.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from hosts import HOSTS, require

DEVIN = HOSTS["devin"]


def _devin_help() -> str:
    binary = require(DEVIN)
    proc = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=15)  # noqa: S603
    return proc.stdout + proc.stderr


@pytest.mark.xfail(
    reason="Devin's -p has no --system-prompt-file equivalent. the isolated agent runner folds "
    "the agent body into the user prompt as a preamble instead. Once this flips, that "
    "workaround can be dropped in favor of a dedicated system-prompt channel, matching the "
    "Claude path.",
    strict=False,
)
def test_devin_has_a_system_prompt_file_flag() -> None:
    assert "--system-prompt-file" in _devin_help()


@pytest.mark.xfail(
    reason="Devin's -p has no --output-format json equivalent. the isolated agent runner's "
    "_extract_json scans raw stdout (startup banner, narration, ANSI codes and all) for the "
    "last valid JSON object instead of parsing a structured envelope. Once this flips, that "
    "extraction can be replaced with real structured parsing, matching the Claude path.",
    strict=False,
)
def test_devin_has_a_json_output_format_flag() -> None:
    assert "--output-format" in _devin_help()


@pytest.mark.xfail(
    reason="Devin's -p has no --add-dir equivalent -- no way to expose more than one "
    "directory to a session short of cwd. the isolated agent runner works around this by "
    "copying every add_dir into one scratch parent and using that as cwd. Once this flips, "
    "multi-directory jobs with separate input and output paths could "
    "skip the copy and grant native access to each real path instead.",
    strict=False,
)
def test_devin_has_an_add_dir_flag() -> None:
    assert "--add-dir" in _devin_help()


@pytest.mark.xfail(
    reason="Devin has no way to export an already-completed session by ID -- only "
    "`--export` on the live -p/interactive invocation itself (confirmed: no env var or "
    "config-file default exists for it either, unlike --model/--sandbox/--permission-mode). "
    "CSP only learns about a session after it has "
    "already started (often already ended), with no influence over its original command "
    "line, so this only produces a transcript for sessions CSP itself launches (its own "
    "live test suite) -- never for a real interactive user. Requested from Cognition as "
    "product feedback. Once Devin supports this, CSP "
    "could export a finished session itself instead of relying on session() having passed --export at "
    "launch time.",
    strict=False,
)
def test_devin_can_export_a_completed_session_by_id() -> None:
    binary = require(DEVIN)
    proc = subprocess.run(  # noqa: S603
        [binary, "help", "export"], capture_output=True, text=True, timeout=15
    )
    assert "unrecognized subcommand" not in proc.stderr


@pytest.mark.xfail(
    reason="Devin exports no session ID env var to its exec tool (the only DEVIN_*_SESSION_ID "
    "string in its binary is DEVIN_OUTPOST_SESSION_ID, an unrelated remote-outpost setting), so "
    "CSP commands run from Devin cannot find the current session. Once this "
    "flips: confirm the variable's exact name and that it holds the same ID the SessionEnd hook "
    "receives, then add it to implementations/clients/cli/src/csp/ops/analytics/context.py.",
    strict=False,
)
def test_devin_exports_a_session_id_env_var() -> None:
    binary = Path(require(DEVIN)).resolve()
    unrelated = b"DEVIN_OUTPOST_SESSION_ID"
    assert re.search(rb"DEVIN_[A-Z_]*SESSION_ID", binary.read_bytes().replace(unrelated, b""))
