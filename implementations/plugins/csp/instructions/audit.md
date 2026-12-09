# Audit (Shared Step)

Audit validates craft content against safety and quality rules. The CLI runs every auditor registered in `auditors.yml` and owns isolated-subagent invocation, verdict validation, lineage sealing, and cleanup.

For every craft, run this command. If the sandbox blocks it, follow [the shared sandbox procedure](sandbox.md).

```bash
csp craft audit <craft_path> --output json
```

Interpret outcomes precisely:

- Exit 0 with `success: true, cleared: true`: continue. Surface warning findings during review.
- Exit 1 with `success: true, cleared: false`: the audit completed and blocked the craft. Surface its findings and message.
- Exit 1 without that structured blocked result: infrastructure failure. Stop and report the error; never classify it as an audit finding or declined craft. A missing or invalid auditor registry is one. Point the user to `csp init check`.

Each finding names the `auditor` that reported it. Name that auditor when you surface the finding.

Do not run the isolated agent, collect files, or seal audit output directly. Those are CLI internals.

## Phase-Specific Behavior

### Share and revise

Audit the staged `craft_path` that `craft clean` returns, never a CraftUri. Publish accepts only a cleared audit of those exact bytes, run on that copy for the destination store. A `craft show` audit does not count. Skip a validated blocked craft from human review and report the reason. Keep warning-only crafts in review and flag their findings.
