---
sidebar_position: 8
---
# config.yml

## Purpose

User feature flags and settings. Backing store for `csp config get/set`. Located at `~/.csp/vault/config/config.yml`.

## Format

Plain YAML. Every top-level key is optional.

```yaml
plugin:
  craft_hint:
    enabled: true         # default on; set false to disable
  craft_hint_reminder:
    enabled: false        # default off; set true for a Stop hook reminder that costs an extra model call per response
  craft_used_notice:
    enabled: true         # default on; Stop hook asks for a line crediting the crafts used in a turn
  workspace_permissions:
    enabled: true         # default on; set false to decline the Claude Code permissions
telemetry:
  enabled: true           # usage statistics and sanitized error reports; set false to disable
  notice: 1               # telemetry notice version the choice was made against; nothing is sent without it

user_ids:
  /srv/crafts/team: github.com/alice-work

draft_store:
  store_uri: csp+file:///Users/alice/drafts/store  # set: `csp config set draft_store.store_uri <uri>`; absent means ~/.csp/vault/data/drafts/store
  user_uri: local/0123456789ab                     # set: `csp config set draft_store.user_uri <identity>`
```

Set GitHub account defaults in [servers.yml](servers.yml.md), with store overrides
in [stores.yml](stores.yml.md). `--user-uri` or `CSP_USER_URI` takes precedence
for store operations on the matching host.

Directory entries in `user_ids` select identities for local file stores. The
longest matching absolute directory wins. Set one with
`csp config set user_ids '<directory>=<identity>'` or remove it with
`csp config set user_ids '<directory>=null'`. The value is split on its last
`=`. CSP drops trailing slashes and rejects `.`, `..`, and empty path segments.
Host entries managed by `csp config set-user-id` serve network discovery.

`draft_store.store_uri` must be the canonical local `csp+file://` URI that `Path.resolve().as_uri()` gives, with no host. The CLI creates the store's parent directory when it is missing. `csp init workspace` creates the store; re-run it after changing the key. There is no env var or flag; set it with `csp config set draft_store.store_uri`.

`draft_store.user_uri` is the identity the CLI writes drafts as. It is a canonical `host/username` identity, such as `local/0123456789ab` or `github.com/alice`. `csp init workspace` saves the identity the user chose with `--draft-user-uri`, or generates a `local/<id>` one, and records it as the curator of the draft store it creates. Drafts cannot be written until it is set. It applies only to the draft store. The draft identity stays private: publishing a draft to another store records that store's identity as the craft's author. `CSP_USER_URI` and `--user-uri` do not apply to drafts.

## Plugin settings

The plugin flags below default to on, except the craft hint reminder, which defaults to off. Disable one with `csp config set plugin.<name>.enabled false`. Enable the reminder with `csp config set plugin.craft_hint_reminder.enabled true`. For what each hook does during a session, see [Agent plugin hooks](https://github.com/craftsharingprotocol/craftsharingprotocol/blob/main/implementations/plugins/docs/plugin-settings/agent-plugin-hooks.md).

### Craft hint

`plugin.craft_hint.enabled` controls the craft hint instructions at session start and the turn-end hint check.

### Craft hint reminder

`plugin.craft_hint_reminder.enabled` controls the extra hint check at turn end while craft hints are enabled. It defaults to off. When on, every response that has no craft hint is followed by a second model call. In one benchmark that switched the whole plugin on and off, input tokens roughly doubled on a short turn (mostly cache reads) and each turn took a few seconds longer. That comparison did not isolate the reminder, so treat the figures as indicative. The session-start craft hint keeps working without it.

### Craft used notice

`plugin.craft_used_notice.enabled` controls the line crediting crafts used during the turn.

### Workspace permissions

`plugin.workspace_permissions.enabled` controls whether CSP reports missing Claude Code workspace permissions. `/csp:setup` sets it to false when you decline them, so later sessions do not report setup as incomplete. It does not add or remove any permission. Run `csp init plugin` to configure the permissions later, which also turns the check back on.

## Telemetry

Use [`csp telemetry status`](../commands/telemetry.md#csp-telemetry-status) to see
whether telemetry is enabled and which setting controls it. Use `csp telemetry enable`
or `csp telemetry disable` to change the saved preference. The CLI stores that preference
as `telemetry.enabled` in this file, with `telemetry.notice` holding the version of the
telemetry notice (`csp telemetry notice`) the choice was made against.
`csp init workspace --telemetry` or `--no-telemetry` records the choice during setup.
Telemetry sends nothing until `telemetry.notice` matches the current notice.

## Fields

<!-- generated:config.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `plugin` | object | no |  | Settings for the CSP plugin. |
| `telemetry` | object | no |  | Daily-batched usage statistics and sanitized CLI error reports |
| `user_ids` | map of string | no | values pattern `^[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+(?![\s\S])` | Identities as host/username. Host keys configure network discovery. Absolute directory keys set an identity for csp+file stores at or beneath that directory, with the longest match winning. |
| `draft_store` | object | no |  | The local draft store, which holds crafts created on this machine before they are published. |

**`plugin`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `craft_hint` | object | no |  | The craft_hint prompt injected at SessionStart |
| `craft_hint_reminder` | object | no |  | The craft hint reminder the Stop hook sends after each response. Off by default because it costs an extra model call per turn |
| `craft_used_notice` | object | no |  | The line crediting the crafts used in a turn, appended to the response by the Stop hook |
| `workspace_permissions` | object | no |  | The check for CSP's workspace permissions in Claude Code. Set to false when the user declines them, so setup is not reported as incomplete. csp init plugin turns it back on |

**`telemetry`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `enabled` | boolean | no | default `true` | Whether the feature is active, defaulting to on |
| `notice` | integer | no | min 1 | Version of the telemetry notice the user last saw when choosing. Absent means none. |

**`draft_store`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `store_uri` | string | no |  | Canonical csp+file:// StoreUri of the draft store. The CLI creates the store's parent directory when it is missing. Absent means &lt;workspace&gt;/vault/data/drafts/store. |
| `user_uri` | string | no | pattern `^[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/[^/\x00-\x20\x7f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+(?![\s\S])` | Identity the CLI writes drafts as, a canonical host/username string such as local/0123456789ab or github.com/alice. csp init workspace saves the identity the user chose, or generates a local one, and drafts cannot be written until it is set. It applies only to the draft store. |

**`plugin.craft_hint`, `plugin.craft_used_notice`, `plugin.workspace_permissions`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `enabled` | boolean | no | default `true` | Whether the feature is active, defaulting to on |

**`plugin.craft_hint_reminder`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `enabled` | boolean | no | default `false` | Whether the feature is active, defaulting to off |

<!-- generated:config.schema.json END -->
