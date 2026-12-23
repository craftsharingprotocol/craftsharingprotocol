# E2E Harness

`csp_e2e` drives the CSP plugin and CLI through an agent host and records each
session. Maintainers run it from a checkout of this repository to test changes
to CSP.

This first part is the harness core. It has no agent host yet, so it can't run
a live session.

- `contracts.py`: the `Host` and `Conversation` interfaces a host implements.
- `session.py`: `AgentSession`, the conversation loop. It enforces the deadline
  and turn budget, calls the reply callback, and sets the session's outcome.
- `records.py`: the turns, the named checks and the `SessionResult` of one
  session.
- `detectors.py`: signals read from a session's result, such as `ran_csp()`,
  which reads the agent's shell calls to tell whether it ran `csp`.
- `checks.py`: `CheckCollector`, which records each condition a test verifies
  as a named check with status `pass`, `fail` or `warn`. A failed check
  doesn't stop the checks after it, and a `warn` is reported without failing
  the session. Checks decide `pass` or `fail` only when the session loop
  recorded no outcome.
- `results.py` and `report.py`: one JSON result and a Markdown transcript per
  session, with every check, and a reliability report across repeated runs. A
  test stores its checks with `record()` before it asserts.
- `repo.py`: finds the checkout the harness runs from.

A session's outcome is `pass`, `fail`, `error`, `timeout`,
`max_turns_exceeded`, `unscripted_question`, `seed_unavailable` or `skipped`.
`error` through `seed_unavailable` come from the session loop. `skipped` comes
from a test that calls `pytest.skip()` or `pytest.xfail()` inside its session.
A test's verdict never replaces any of these six.

## See how the pieces fit together

[`examples/walkthrough.py`](examples/walkthrough.py) runs a few sessions
against a scripted stand-in agent, one for each outcome. It then prints a
transcript and the reliability report. Each PR in the stack extends it with
what that PR adds.

```sh title="Terminal"
uv run --project tools/e2e python tools/e2e/examples/walkthrough.py
```

## Run the tests

The unit tests use a scripted in-memory host. They need no model, API key or
agent CLI.

```sh title="Terminal"
make test-e2e
```

## Report on a run

```sh title="Terminal"
cd tools/e2e
uv run python -m csp_e2e.report --dir RESULTS_DIR --run-id RUN_ID
```

The report marks a scenario that never passed as failing, and one whose
attempts disagree as flaky. Sessions with outcome `seed_unavailable` or
`skipped` didn't reach a verdict. The report lists them separately and counts
them neither as passes nor as failures. It also lists any result file it can't
read, since that session is missing from the counts. It exits with status 1
when a session that ran did not pass or a result file can't be read, and 2 when
no session ran.
