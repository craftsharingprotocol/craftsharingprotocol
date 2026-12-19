---
title: Configure plugin features
sidebar_position: 6
---
# Configure plugin features

Use feature settings to control the prompts, notices, and other behavior you see from CSP. Run these commands in a terminal against the same workspace your agent uses.

## Turn on the extra craft hint check

The [craft hint reminder](agent-plugin-hooks.md#during-work-and-at-the-end-of-a-turn) is off by default. When you turn it on, the agent checks once more at the end of every turn for a craft worth capturing, and a bare `⬡` means it found none.

That check is an extra model call on every turn that has no craft hint. In one benchmark that switched the whole plugin on and off, input tokens roughly doubled on a short turn, mostly as cache reads, and each turn took a few seconds longer. That comparison did not isolate the reminder, so treat the figures as indicative. The craft hint at session start still works without it. See [Token usage](token-usage.md#craft-hint-reminder) for the details.

```sh title="Terminal"
csp config set plugin.craft_hint_reminder.enabled true
csp config get plugin.craft_hint_reminder.enabled
```

The second command prints `True`. To turn the check off again, reset the setting to its default.

```sh title="Terminal"
csp config reset plugin.craft_hint_reminder.enabled
```

## Choose another feature

Use the same commands with the setting for the feature you want to change.

| Feature | Setting |
| --- | --- |
| [Craft hint](../../../clients/cli/docs/workspace/config.yml.md#craft-hint) | `plugin.craft_hint.enabled` |
| [Craft hint reminder](../../../clients/cli/docs/workspace/config.yml.md#craft-hint-reminder) | `plugin.craft_hint_reminder.enabled` |
| [Craft used notice](../../../clients/cli/docs/workspace/config.yml.md#craft-used-notice) | `plugin.craft_used_notice.enabled` |
| [Workspace permissions check](../../../clients/cli/docs/workspace/config.yml.md#workspace-permissions) | `plugin.workspace_permissions.enabled` |
