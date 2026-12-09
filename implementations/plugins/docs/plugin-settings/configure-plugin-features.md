---
title: Configure plugin features
sidebar_position: 6
---
# Configure plugin features

Use feature settings to control the prompts, notices, and other behavior you see from CSP. Run these commands in a terminal against the same workspace your agent uses.

## Turn off the extra craft hint check

If you see a bare `⬡` at the end of a turn, the [craft hint reminder](agent-plugin-hooks.md#during-work-and-at-the-end-of-a-turn) asked the agent to check once more for a craft worth capturing. To turn off that extra check, set the reminder flag.

```sh title="Terminal"
csp config set plugin.craft_hint_reminder.enabled false
csp config get plugin.craft_hint_reminder.enabled
```

The second command prints `False`. Reset the setting to restore the default.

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
