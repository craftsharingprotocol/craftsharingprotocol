---
sidebar_position: 3
---
# csp.craft.loaded.jsonl

Append-only local history of verified, audited craft content deliveries. The
client records a delivery when it returns the main `CRAFT.md` as ready content,
with any referenced preferences confirmed.
Previews, unresolved entrypoints, and supporting files alone do not count.
Usage is recorded without requiring agent host or conversation attribution.

Records follow the [analytics event format](analytics.md) with
`event_name: csp.craft.loaded`. Local records are retained in `~/.csp/vault/data/analytics/`. Product telemetry sends only
eligible daily aggregates.

## Fields

<!-- generated:craft_loaded.schema.json BEGIN -->
<!-- Rendered from the Pydantic models by `make schemas`. Edits between the markers are overwritten. -->

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `schema_version` | integer | no | must be `4` |  |
| `event_id` | string | yes | pattern `^evt_[0-9a-f]{32}$` | Identity of this occurrence, preserved across retries. |
| `timestamp` | string | yes | pattern `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$` | UTC event time in RFC 3339 format with millisecond precision. |
| `event_name` | string | no | must be `"csp.craft.loaded"` |  |
| `attributes` | object | yes |  |  |

**`attributes`**

| Field | Type | Required | Constraints | Description |
| --- | --- | --- | --- | --- |
| `csp.client.name` | string | no | one of `cli`, `mcp`, `plugin`, `sdk`, `api` |  |
| `csp.client.version` | string | no | 1-120 chars |  |
| `csp.agent_host.name` | string | no | 1-120 chars |  |
| `csp.agent_host.version` | string | no | 1-120 chars |  |
| `gen_ai.agent.name` | string | no | 1-120 chars |  |
| `gen_ai.agent.version` | string | no | 1-120 chars |  |
| `gen_ai.conversation.id` | string | no | 1-120 chars |  |
| `enduser.pseudo.id` | string | no | pattern `^analytics_[0-9a-f]{32}$` |  |
| `csp.telemetry.environment` | string | no | one of `production`, `development`, `test` |  |
| `csp.craft.uri` | string | yes |  |  |
| `csp.craft.id` | string | yes |  |  |

<!-- generated:craft_loaded.schema.json END -->
