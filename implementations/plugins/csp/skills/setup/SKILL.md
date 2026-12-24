---
name: setup
description: Sets up or removes CSP itself. Initializes the local workspace and optional Claude Code permissions, or uninstalls CSP and keeps a backup of the workspace. Triggers on "set up CSP", "initialize CSP", "install CSP", "uninstall CSP", "remove CSP", `csp init`. Uninstall runs only when the user asks for it. Adding stores, sources or publishing destinations belongs to `connect`.
argument-hint: "[uninstall] [team-store-url] [--as <alias>]"
allowed-tools: Bash(csp --version), Bash(csp telemetry notice), Bash(csp telemetry status), Bash(csp --output * telemetry status), Bash(csp --output * telemetry notice), Bash(csp init *), Bash(csp --output * init *), Bash(csp --workspace * init *), Bash(csp store sources add *), Bash(csp --output * store sources add *), Bash(csp servers list *), Bash(csp servers add *), Bash(csp --output * servers list *), Bash(csp --output * servers add *), Bash(csp --output plain config get), Bash(bash */csp/scripts/install_csp_cli.sh*), Bash(csp store list *), Bash(csp --output * store list*), Bash(csp config get --output plain), Bash(csp config get plugin.workspace_permissions.enabled), Bash(csp config set plugin.workspace_permissions.enabled false), Read, AskUserQuestion, exec
---

# CSP Setup

Install or remove CSP.

- No argument, a request to set up CSP, or a team-store URL: follow [init.md](init.md).
- `uninstall`, or a request to remove CSP: follow [uninstall.md](uninstall.md).
  Start it only when the user asked to remove CSP. It confirms every change
  before making it. The teardown script is not pre-approved, so the host asks
  before it runs.

## Related Skills

On unexpected failure, follow [the shared failure step](../../instructions/report-failure.md).
