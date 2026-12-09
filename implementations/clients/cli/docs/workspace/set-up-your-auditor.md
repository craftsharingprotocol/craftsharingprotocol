---
title: Set up your auditor
sidebar_position: 7
---
# Set up your auditor

CSP checks craft content with the auditors in your workspace's `auditors.yml`. To set up the built-in model-backed auditor, choose an installed agent host. You can also register a trusted program to add your own policy checks.

## Choose the audit host

Run the workspace readiness check.

```sh title="Terminal"
csp init workspace --check
```

If the workspace needs initialization, run `csp init workspace`. It creates the default `security` auditor entry if `auditors.yml` is missing. In the default workspace, the file is at `~/.csp/vault/config/auditors.yml`.

The built-in auditor detects the current agent host. To pin a host, append `--host` and the host name to the existing `security.command` argument list. Keep the Python path that CSP wrote for your installation. For example, the command for Claude Code ends with `-m csp.workflow.security_auditor --host claude`. Use `codex` or `devin` for those installed, signed-in hosts.

The runner selects the model for the built-in auditor. It requests Sonnet on Claude Code and Devin and uses the Codex default on Codex. The [agent host setting](auditors.yml.md#agent-host) is the supported choice in the registry.

## Add your own policy check

Write a trusted auditor program using the [request and response contract](auditors.yml.md#request) and the [shell example](auditors.yml.md#response). An auditor runs with your permissions.

Save the script next to `auditors.yml` and add the following entry to the existing `auditors` mapping alongside `security`.

```yaml
auditors:
  content-policy:
    command: ["bash", "content-policy.sh"]
    version: "1"
```

Every registered auditor must clear the craft. Increase the entry's `version` when its implementation or policy changes.

## Verify the setup

Run the readiness check again, then use [`csp craft audit`](../commands/craft.md#csp-craft-audit) on a local test craft. Replace the path with a folder containing a `CRAFT.md` you can use for testing.

```sh title="Terminal"
csp init workspace --check
csp craft audit ./test-craft --output json
```

For a passing test craft, the response includes a verdict like this. The excerpt omits the revision and other details.

```json
{
  "cleared": true,
  "findings": [],
  "auditors": [
    {"auditor": "content-policy", "version": "1", "cleared": true, "findings": [], "message": "Policy check passed."},
    {"auditor": "security", "version": "1", "cleared": true, "findings": [], "message": "No issues found."}
  ]
}
```

With a custom policy, also test a craft it should block. Expect `"cleared": false` and check the finding or auditor message for the reason. Run an explicit audit after changing the registry. See how [saved results are reused](audit-records.md#reuse-and-registry-changes).
