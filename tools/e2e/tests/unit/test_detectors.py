"""Signals read from a session's result: whether the agent ran csp."""

from __future__ import annotations

import pytest

from csp_e2e.detectors import ran_csp
from csp_e2e.records import SessionResult, ToolInfo, Turn, now


@pytest.mark.parametrize(
    ("command", "ran"),
    [
        ("csp craft search jitter", True),
        ("/bin/zsh -lc 'csp craft search jitter'", True),
        ("bash -c '/tmp/bin/csp craft show csp+file:///store#craft_example'", True),
        ("echo 'csp craft search jitter'", False),
        ("/bin/zsh -lc \"echo 'csp search'\"", False),
        ("cat csp-results.json", False),
        ("csp '", False),
        ("cd /repo && csp status", True),
        ("CSP_WORKSPACE=/w csp status", True),
        ("bash -lc 'cd /repo && csp status'", True),
        ("bash --login -c 'csp status'", True),
        ("env csp status", True),
        ("env -i PATH=/usr/bin csp status", True),
        ("uv run csp status", True),
        ("uv run --project implementations/clients/cli csp status", True),
        ("csp --output json craft search x | jq -r '.hits[].uri'", True),
        ("cd /repo # the checkout\ncsp status", True),
        ("cd /repo && \\\n  csp status", True),
        ("(cd /repo; csp status)", True),
        ("for u in $(csp craft list); do echo $u; done", True),
        ("echo 'a && csp status'", False),
        ("which csp && echo found", False),
        ("csp status; echo '", False),
        ("bash script.sh csp", False),
        ("uv run pytest -k csp", False),
    ],
)
def test_csp_evidence_recognizes_shell_wrappers_without_accepting_mentions(command: str, ran: bool) -> None:
    result = SessionResult(
        "s",
        "search",
        "query",
        now(),
        "r",
        turns=[Turn(1, now(), "assistant", "tool_use", tool=ToolInfo("command_execution", input=command))],
    )
    assert ran_csp(result) is ran
