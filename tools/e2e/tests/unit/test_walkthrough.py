"""The walkthrough example runs as documented and shows every outcome it says it shows."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from csp_e2e.results import load_results

WALKTHROUGH = Path(__file__).resolve().parents[2] / "examples" / "walkthrough.py"


def test_the_walkthrough_shows_each_outcome_a_transcript_and_the_report(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(WALKTHROUGH), "--results", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    (run,) = tmp_path.iterdir()
    outcomes: dict[str, list[str]] = {}
    for record in load_results(tmp_path, run.name):
        outcomes.setdefault(record.test_name, []).append(record.outcome)
    assert {name: sorted(found) for name, found in outcomes.items()} == {
        "status_check": ["pass"],
        "craft_question": ["pass"],
        "forgot_csp": ["fail"],
        "unexpected_question": ["unscripted_question"],
        "endless_questions": ["max_turns_exceeded"],
        "stuck_agent": ["timeout"],
        "old_release": ["seed_unavailable"],
        "list_crafts": ["fail", "fail", "pass"],
    }
    table = [line for line in done.stdout.splitlines() if " pass (" in line or " did not run" in line]
    rows = {line.split()[0]: line for line in table}
    assert "1/3 pass (33%)" in rows["list_crafts"] and rows["list_crafts"].endswith("** FLAKY **")
    assert done.stdout.count("** FLAKY **") == 1
    assert rows["forgot_csp"].endswith("** FAILING **")
    assert rows["old_release"].endswith("did not run  (1 seed unavailable)")
    assert "csp craft show retry-calls" in done.stdout
    # craft_question's transcript lists each of its checks; the warn is shown, and the session still passes.
    checks = [line.strip() for line in done.stdout.splitlines() if line.strip().startswith(("- pass:", "- warn:"))]
    assert checks == [
        "- pass: ran csp (behavior)",
        "- pass: showed retry-calls (behavior)",
        "- warn: answered in one turn (behavior)",
    ]
    assert "## Checks (2 pass, 1 warn)" in done.stdout and "> took 2 user turns to answer" in done.stdout
