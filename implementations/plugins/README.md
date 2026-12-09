# CSP Agent Plugin

<img src="../../docs/logos/implementation/csp-agent-kit-banner.svg" width="1280" alt="CSP Agent Kit" />

The [CSP Agent Kit](docs/agent-kit.md) plugin adds skills, hooks, and specialized subagents to Claude Code, Devin CLI, and Devin Desktop. It uses the [CSP CLI](../clients/cli/README.md) to work with crafts and stores.
See a [craft hint in action](docs/agent-kit.md#how-it-works).

## Requirements

- Python 3.11+
- `uv` to install and run the paired CSP CLI
- GitHub CLI (`gh`) authenticated
- Claude Code with plugin support (tested with 2.1.340), or Devin CLI and Desktop with plugin beta access

## Devin Compatibility

Devin installs this Claude-layout package directly and exposes skills as `/csp:<name>`. The plugin's `AGENTS.md` maps host-specific tool and subagent names. Its `hooks/hooks.json` registers Devin lifecycle hooks.

For automatic Devin transcript import, launch with `devin --export`. The `SessionEnd` hook uses Devin's session ID to locate the default ATIF export, validates that the rewrite completed, and imports it. Startup context, CLI version sync, craft usage tracking, and telemetry flushing also remain available in Devin CLI and Desktop.

## Portable Package

The installable package is `csp/`. Its root `plugin.json` targets
[Agent Plugins 1.0](https://agent-plugins.org/specification). The repository's
`.agents/plugins/marketplace.json` catalog points Codex at this same package and
follows OpenAI's [marketplace metadata format](https://developers.openai.com/plugins/build/plugins?install-scope=workspace#marketplace-metadata).
Add the repository with `codex plugin marketplace add craftsharingprotocol/craftsharingprotocol`, then
select CSP in the plugin browser.

The Codex catalog enables package discovery. Full workflow support still requires
host integrations for tool invocation, approvals, and lifecycle events.

Skill names match their directories. Claude Code and Devin expose `skills/setup/`
as `/csp:setup`; other clients use their native skill picker or invocation syntax.

Run `make plugin-package` to generate the portable manifest from
`csp/.claude-plugin/plugin.json` and bundle the [CLI docs](../clients/cli/docs/) linked by skills,
including the CLI pages those docs link to.

Execution support depends on the host's capabilities:

| Capability | Requirement |
| --- | --- |
| CLI workflows | CSP CLI and terminal execution |
| Extraction | Child agents with the required tools |
| Craft ranking | Current agent, with optional native child-agent delegation |
| Audit and cleaning | The isolated runner's Claude, Codex, or Devin integration |
| Session capture and startup hooks | Existing Claude Code or Devin integration |

Codex packaging disables automatic discovery of the Claude lifecycle hooks.
Host integrations must preserve the approvals, audited reads, and isolation requirements of the skills they run.

## Architecture

CSP combines three layers:

### 1. Skills (Command Interface)

Skills are agent instructions invoked inside the host. Terminal commands are
provided by the paired [CSP CLI](../clients/cli/README.md).

| Skill | File | Description |
|-------|------|-------------|
| `/csp:setup` | `skills/setup/SKILL.md` | Set up the local workspace and permissions, or remove CSP with `/csp:setup uninstall`. |
| `/csp:capture` | `skills/capture/SKILL.md` | Mine sessions in batch, or capture one artifact now, as drafts in the draft store |
| `/csp:share` | `skills/share/SKILL.md` | Publish drafts, or copy a craft between stores, without the daily cycle |
| `/csp:revise` | `skills/revise/SKILL.md` | Edit a draft, publish an edited revision of a published craft, deprecate it, revoke a revision, or delete the craft or one revision |
| `/csp:discover` | `skills/discover/SKILL.md` | Search configured stores for a need, rank results, load audited content |
| `/csp:connect` | `skills/connect/SKILL.md` | Search for stores, manage sources and destinations, set up a publishing store, register backends |
| `/csp:issue` | `skills/issue/SKILL.md` | File a bug or feature request on the CSP tracker |

For terminal use, inspect the command's help or the
[generated command reference](../clients/cli/docs/commands/index.md):

```bash
csp --help
csp craft search --output json
csp schema list
```

You can put `--workspace`, `--debug`, and `--output` at the end of any command.
Keep `--server` with the `store` group, as in `csp store --server team search --output json`.
A leading `--user-uri` selects the caller. On `csp servers add file`, it sets the file backend's writer.

`csp craft` searches, loads, creates, and publishes crafts. `csp store` configures
sources, trust, publishing destinations, and store metadata.

### 2. Skill procedures

Capture's batch and inline modes share [the extraction procedure](csp/skills/capture/extract.md).
Discover owns [craft ranking](csp/skills/discover/ranking.md). Skills can pass
these procedures to a child agent selected by the host or apply them directly.

`csp craft audit` and `csp craft clean` run their procedures through the
CLI's isolated runner. The runner
owns model selection, tool permissions, and host execution. Its isolation requirements apply on every host.

### 3. Hooks

See [Agent plugin hooks](docs/plugin-settings/agent-plugin-hooks.md) for session events, turn glyphs, and the feature flags that control them.

## Directory Layout

```
implementations/plugins/
├── README.md
├── csp/                        # Installable plugin
│   ├── hooks/                  # Session and tool-use hooks
│   ├── prompts/                # Hook prompt templates
│   ├── references/             # CLI pages linked by skills
│   │   ├── commands/
│   │   └── workspace/
│   ├── scripts/                # CLI install, setup and uninstall, issue filing, and isolated agents
│   ├── skills/                 # One directory per skill
│   └── plugin.json             # Generated Agent Plugins manifest
└── tests/                      # Hook, script, and agent-host tests
```

`CLAUDE_PLUGIN_ROOT` is set by Claude Code to the plugin's installed directory (typically `~/.claude/plugins/csp/implementations/plugins/csp`). Skill files reference it to locate skill procedures, rankers, and scripts at runtime.

## Disabling the Plugin

To temporarily disable CSP without removing your data, use Claude Code's native plugin management:

**Claude Code Settings → Plugins → CSP → Disable**

All data in `~/.csp/` is preserved. Re-enable the same way when ready.

## Data Flow

```
Work session
  → the host keeps its own transcript (Claude Code under ~/.claude/projects, Devin with
    `--export`). CSP reads it in place and copies nothing.

Daily cycle (/csp:capture, then /csp:share):
  Capture:  select sessions → extract candidates → rank → human review
            → create approved crafts in the private draft store
            → complete review of the exact session revisions
  Share:    confirm one destination → clean a copy of the draft → audit → review → publish
            → deprecate the draft in favor of the published craft

```

## References

- [Protocol overview](../../README.md)
- [Workspace files](../clients/cli/docs/workspace/)
- [CLI commands](../clients/cli/docs/commands/index.md)
- [Share what you learned](docs/crafts/share-what-you-learned.md)
- [CSP specification](../../specification/spec)
