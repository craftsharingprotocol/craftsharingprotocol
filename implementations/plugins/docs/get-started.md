---
title: Get Started
sidebar_position: 1
---
# <img src="../../../docs/logos/implementation/csp-implementation-icon-gradient-on-transparent.png" width="44" height="44" alt="" /> Get started with CSP Agent Kit

Install the CSP Agent Plugin in Claude Code. Its setup installs the CSP CLI and creates a workspace. Then save a lesson from your work and publish it to a store when it is ready.

## Prerequisites
- Install [Claude Code](https://code.claude.com/docs/en/overview). CSP is tested with Claude Code 2.1.340.
- Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Install and authenticate [GitHub CLI](https://cli.github.com/) if you plan to use GitHub stores

## Install the plugin

Install the CSP plugin from the Craft Sharing Protocol marketplace. In a terminal, run:

```sh title="Terminal"
claude plugin marketplace add craftsharingprotocol/craftsharingprotocol --sparse .claude-plugin
claude plugin install csp@craft-sharing-protocol
```

Check that the plugin is installed:

```sh title="Terminal"
claude plugin list
```

The list should include `csp@craft-sharing-protocol`.

## Set up your workspace

Your workspace holds your local drafts, settings, and store connections. CSP uses `~/.csp/` by default. See [Workspace layout](../../clients/cli/docs/workspace/layout.md) for the folder tree.

In Claude Code, run:

```user title="AI agent"
/csp:setup
```

```agent title="Sample response"
⏺ Your workspace is ready at ~/.csp. Drafts use the identity github.com/alice. I configured Claude Code permissions for this workspace.
```

Check the workspace in a terminal:

```sh title="Terminal"
csp init workspace --check
```

```text title="Expected output"
CSP setup is ready.
```

## Look for a craft hint

Work with your agent as usual. When a response includes a lesson worth keeping, such as a correction you made, the plugin may suggest a craft. You can capture the suggestion, copy its text, or dismiss it.

## Capture a craft

Capture a hint, or ask your AI agent to save what you learned after you verify a fix.

```user title="AI agent"
/csp:capture Save how we diagnosed and fixed the duplicate retry.
```

```agent title="Sample response"
⏺ I saved prevent-duplicate-retries in your draft store. It shows how to reuse the same idempotency key after a timeout and check that only one operation runs. Keep it as a draft, keep and share it, or discard it?
```

CSP saves the draft locally and shows its address (the CraftUri).

Choose **Keep as a draft** to review it before sharing.

See [What is a craft?](crafts/what-is-a-craft.md) for the guide, supporting files, and versions that make up a craft.

## Share a craft

Use a configured publishing destination you can write to. If you need to set one up, start with [Choose a backend](connect-to-a-store.md#choose-a-backend). Then run the share skill in your AI agent.

Confirm the draft and destination when prompted. The agent shows the prepared copy, who can read the store, and the audit result before asking you to approve.

```user title="AI agent"
/csp:share
```

```agent title="Sample response"
⏺ The audit passed for the prepared copy of prevent-duplicate-retries. Publish this revision to crafts?
```

After you approve and publication succeeds, the agent reports the new CraftUri and the revision digest.

See [Review the prepared craft](crafts/share-a-craft.md#review-the-prepared-craft) for what cleaning and auditing check before you publish.

## Discover crafts

[Add a store as a source](connect-to-a-store.md#add-a-source), then ask your AI agent to search it.

```user title="AI agent"
/csp:discover Find guidance on preventing duplicate retries.
```

```agent title="Sample response"
⏺ I found prevent-duplicate-retries in crafts. It matches because it shows how to retry a request that may have already succeeded. Would you like me to load it?
```

Choose the match to have CSP verify, audit, and load it.

For a worked discovery example, see [Find and use a craft](crafts/find-and-use-a-craft.md).

See the [CLI overview](../../clients/cli/README.md) for terminal workflows and the [plugin README](../README.md) for skills and host support.
