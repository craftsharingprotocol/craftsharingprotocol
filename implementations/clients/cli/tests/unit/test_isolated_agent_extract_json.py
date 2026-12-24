"""Unit tests for the isolated agent runner's _extract_json.

Same deliberate exception to this directory's "exercise as subprocesses"
convention as test_host_detection.py, and for the same reason: this is pure
text-processing logic, not shell orchestration, and the cases that matter
here (a real Devin CLI transcript's banner text, ANSI codes, multiple brace
pairs) are far easier to construct as literal strings than to reproduce by
actually running a real session.

These cases exist because `make test-hosts-live` surfaced a real failure:
a real Devin audit run's response was reported as
'"\\x1b[1mWelcome to Devin ...\\x1b[0m to get started."' -- the CLI's own
startup banner, not the agent's actual answer. The previous algorithm took
the outermost span (first `{` in the whole text to last `}` in the whole
text), which breaks the moment a long real transcript has more than one
brace pair anywhere in it.
"""

from __future__ import annotations

import json

import pytest

from csp.providers.isolated_agent import runner

ria = runner


def test_bare_json() -> None:
    assert ria._extract_json('{"cleared": true}') == ('{"cleared": true}', True)


def test_fenced_json() -> None:
    candidate, ok = ria._extract_json('```json\n{"cleared": true}\n```')
    assert ok
    assert candidate == '{"cleared": true}'


def test_json_embedded_in_prose() -> None:
    candidate, ok = ria._extract_json('Here is the result: {"cleared": true} -- done.')
    assert ok
    assert candidate == '{"cleared": true}'


def test_strips_ansi_escape_codes() -> None:
    # A real captured Devin stdout line, abbreviated.
    text = '\x1b[1mWelcome to Devin CLI!\x1b[0m\n\n {"cleared": true}'
    candidate, ok = ria._extract_json(text)
    assert ok
    assert candidate == '{"cleared": true}'


def test_last_valid_json_wins_over_an_earlier_brace_pair() -> None:
    """The exact failure mode make test-hosts-live caught.

    A banner or narrative line can coincidentally contain a brace pair that
    is not valid JSON on its own (e.g. quoting a shell variable, or -- as
    here -- a stray pair that doesn't parse). The old "first { to last }"
    span would have spliced across both pairs into one broken blob; this
    decodes at each brace and keeps the last object that parses.
    """
    text = 'Config was {not: valid, just for show}. Final answer: {"cleared": true, "craft_path": "/x"}'
    candidate, ok = ria._extract_json(text)
    assert ok
    assert candidate == '{"cleared": true, "craft_path": "/x"}'


def test_real_devin_banner_then_narration_then_json() -> None:
    """A close approximation of the actual transcript shape that failed."""
    text = (
        "\x1b[1mWelcome to Devin CLI!\x1b[0m\n\n"
        " \x1b[32m✓\x1b[0m Logged in as alice@example.com.\n\n"
        "You're all set. Run devin to get started.\n"
        "Results:\n\n"
        "1. Inspected the craft. No critical findings.\n"
        "2. Wrote craft_audit.yaml.\n\n"
        '{"cleared": true, "craft_path": "/tmp/x/hello-world-craft"}'
    )
    candidate, ok = ria._extract_json(text)
    assert ok
    assert candidate == '{"cleared": true, "craft_path": "/tmp/x/hello-world-craft"}'


@pytest.mark.parametrize(
    "description",
    ["unexpected } in example", "unexpected { in example", 'quoted \\"}\\" text', "a {nested} pair"],
)
def test_braces_and_escaped_quotes_inside_strings_do_not_split_a_verdict(description: str) -> None:
    verdict = (
        '{"schema_version": 1, "cleared": false, "findings": [{"file": "CRAFT.md", "severity": "critical", '
        f'"category": "secret", "description": "{description}"}}], "message": "blocked"}}'
    )
    candidate, ok = ria._extract_json(f"\x1b[1mWelcome to Devin CLI!\x1b[0m\nStarting {{session}}\n{verdict}\nDone.")
    assert ok
    assert candidate == verdict
    assert json.loads(candidate)["findings"][0]["description"] == json.loads(f'"{description}"')


def test_an_object_nested_in_the_last_verdict_is_not_returned_alone() -> None:
    verdict = '{"cleared": true, "findings": [{"file": "CRAFT.md"}]}'
    assert ria._extract_json(f"{{not json}} {verdict}") == (verdict, True)


def test_no_json_anywhere_falls_back_to_stripped_text() -> None:
    candidate, ok = ria._extract_json("  just prose, no braces at all  ")
    assert not ok
    assert candidate == "just prose, no braces at all"


def test_unbalanced_braces_do_not_crash() -> None:
    candidate, ok = ria._extract_json('{"cleared": true')
    assert not ok
    assert candidate == '{"cleared": true'


# ---------------------------------------------------------------------------
# An audit verdict closed early, with findings written after it
# ---------------------------------------------------------------------------


def _finding(severity: str, description: str) -> dict:
    return {"file": "CRAFT.md", "severity": severity, "category": "credential-access", "description": description}


def _split_reply(cleared: bool, first: dict, *rest: object) -> str:
    """A reply in the shape a real audit returned: ``]}`` too soon, then the other findings, then the message."""
    verdict = json.dumps({"cleared": cleared, "findings": [first]})
    return f'{verdict}, {", ".join(json.dumps(item) for item in rest)}], "message": "Summary."}}'


@pytest.mark.parametrize("wrap", ["{}", "```json\n{}\n```", "Here is the verdict: {}"])
def test_findings_after_an_early_close_are_kept_with_the_audit_verdict(wrap: str) -> None:
    findings = [_finding("critical", "a password"), _finding("warning", "a host"), _finding("warning", "a path")]
    candidate, ok = ria._extract_json(wrap.replace("{}", _split_reply(False, *findings)), "audit")
    assert ok
    assert json.loads(candidate) == {"cleared": False, "findings": findings}


def test_the_last_audit_verdict_wins_and_keeps_only_what_follows_it() -> None:
    draft = json.dumps({"cleared": True, "findings": [_finding("warning", "draft")]})
    final, stray = _finding("critical", "final"), _finding("warning", "stray")
    candidate, _ = ria._extract_json(f"{draft}\n{_split_reply(False, final, stray)}", "audit")
    assert json.loads(candidate) == {"cleared": False, "findings": [final, stray]}


def test_an_audit_reply_without_a_verdict_keeps_its_last_object() -> None:
    first, last = _finding("warning", "first"), _finding("critical", "last")
    candidate, ok = ria._extract_json(f"{json.dumps(first)}, {json.dumps(last)}", "audit")
    assert ok
    assert json.loads(candidate) == last


def test_only_an_audit_reply_is_rejoined() -> None:
    stray = _finding("warning", "stray")
    candidate, _ = ria._extract_json(_split_reply(True, _finding("warning", "first"), stray), "clean")
    assert json.loads(candidate) == stray
