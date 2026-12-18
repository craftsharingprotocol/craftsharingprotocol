---
title: Agent plugin hooks
sidebar_position: 2
---
# How the agent plugin uses hooks

CSP uses Claude Code's lifecycle hooks to give the agent context at the start of a session, notice opportunities to capture a craft, and credit crafts used in a response. The plugin supplies the prompts. The CLI owns workspace settings, recorded craft use, and the craft operations that the skills invoke.

## At session start

`SessionStart` checks workspace setup, keeps the paired CLI in sync, and reports the plugin version.

The hook adds two prompts to the agent's context. The [craft hint](../../../clients/cli/docs/workspace/config.yml.md#craft-hint) gives the agent criteria for spotting a reusable lesson and a format for showing it. The discovery prompt tells the agent when to check configured sources with `/csp:discover`.

## During work and at the end of a turn

The `PostToolUse` read hook records reads of plugin skill files as local analytics events. The CLI records verified craft loads separately. The `Stop` hooks use the following cues in the response.

| Cue | What it means | Config |
| --- | --- | --- |
| `⬣ Craft hint` | The agent spotted a lesson you can save with `/csp:capture`. | [Craft hint](../../../clients/cli/docs/workspace/config.yml.md#craft-hint) |
| `⬡` on its own | Appears only if you turned the turn-end reminder on. The reminder asked the agent for one more check, and the agent reported no new hint. The one-character reply keeps that check brief. | [Craft hint reminder](../../../clients/cli/docs/workspace/config.yml.md#craft-hint-reminder) |
| `⬡ Craft used:` | The CLI recorded a craft load during the turn. The footer names the craft and can credit its creator and source store. | [Craft used notice](../../../clients/cli/docs/workspace/config.yml.md#craft-used-notice) |

The `Stop` hint reminder runs when hints are enabled and the response does not already contain a craft hint. Both turn-end hooks skip continuations that a previous `Stop` hook triggered. They also skip headless runs such as `claude -p`, where the extra turn would replace the answer as the run's result; see [token usage](token-usage.md) for the `CSP_STOP_HOOKS_HEADLESS` override. They also skip headless runs such as `claude -p`, where the extra turn would replace the answer as the run's result; see [token usage](token-usage.md) for the `CSP_STOP_HOOKS_HEADLESS` override. To keep the session-start guidance and stop the extra turn-end check, use the [reminder flag](../../../clients/cli/docs/workspace/config.yml.md#craft-hint-reminder).

## At session boundaries

`SessionStart` and `SessionEnd` give the CLI a chance to flush queued [telemetry](../../../clients/cli/docs/workspace/analytics.md#delivery) for completed days. The [telemetry flag](../../../clients/cli/docs/workspace/config.yml.md#telemetry) controls delivery of usage statistics and sanitized error reports.
