---
sidebar_position: 4
---
# Analytics events

CSP records craft loads, skill reads, operation results, and unexpected errors
in the workspace. View local craft counts with [`csp usage`](../commands/usage.md).
When product telemetry is enabled, CSP can send eligible daily usage and error
batches. Inspect or control delivery with [`csp telemetry`](../commands/telemetry.md).

Local analytics use one JSON object per JSONL line. The envelope identifies the
occurrence and its time. Plain key/value attributes describe the operation and
observed caller. Unknown optional attributes are omitted. Error events also carry a
validated diagnostic report.

All canonical events are retained under `~/.csp/vault/data/analytics/`. Each event name identifies one JSONL stream:

```text
analytics/
  id
  csp.craft.loaded.jsonl
  csp.skill.read.jsonl
  csp.operation.completed.jsonl
  csp.error.captured.jsonl
.cache/telemetry/
  queue.jsonl
  pending_delivery.json
```

One event-store provider owns all four streams. Local reports and telemetry
read the same records. Events remain available when telemetry is disabled or
its queue is cleared. CSP does not automatically delete local event history.

```json
{
  "schema_version": 4,
  "event_id": "evt_0123456789abcdef0123456789abcdef",
  "timestamp": "2026-11-07T15:30:00.000Z",
  "event_name": "csp.craft.loaded",
  "attributes": {
    "csp.craft.uri": "csp+file:///crafts#craft_4z3gq4mysx9j79mr9dby5grfgq@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "csp.craft.id": "craft_4z3gq4mysx9j79mr9dby5grfgq",
    "csp.client.name": "cli",
    "csp.client.version": "0.1.0",
    "csp.agent_host.name": "claude-code",
    "csp.agent_host.version": "1.2.3",
    "gen_ai.agent.name": "csp:extract-agent",
    "gen_ai.conversation.id": "actual-conversation-id",
    "enduser.pseudo.id": "analytics_0123456789abcdef0123456789abcdef"
  }
}
```

| Field | Description |
| --- | --- |
| `schema_version` | Local event format version, `4`. Other versions are rejected. |
| `event_id` | Unique `evt_` identity followed by 32 hexadecimal characters. Retries preserve this value. |
| `timestamp` | UTC event time with millisecond precision, in RFC 3339 format. |
| `event_name` | Event definition determining the required subject attributes. |
| `attributes` | Validated attributes. Unknown keys are rejected. |

## Events

| Event | Required subject attributes | Meaning |
| --- | --- | --- |
| `csp.craft.loaded` | `csp.craft.uri`, `csp.craft.id` | Verified, audited content from an exact revision was delivered to the caller. |
| `csp.operation.completed` | `csp.operation.name`, `csp.operation.success` | A registered operation completed, successfully or unsuccessfully. |
| `csp.skill.read` | `gen_ai.skill.name`, `gen_ai.skill.resource.name` | A packaged Agent Skill instruction was read. |
| `csp.error.captured` | `csp.operation.name`, `csp.error.fingerprint`, `csp.error.report` | An unexpected exception escaped the installed CLI command. |

Subject attributes from another event are rejected. Craft IDs must match the
pinned CraftUri. Operation names are registered command or tool names, never
argument values. Operation success is a boolean.

`csp craft show` records delivery when it returns a ready
`CRAFT.md` entrypoint. See [craft load events](csp.craft.loaded.jsonl.md) for
the delivery rules.
Content delivery does not establish that a craft was applied or improved a task.

Skill reads use the name declared in the skill's `SKILL.md` and the accessed
document's path relative to that skill directory. Reading
`skills/discover/ranking.md` records:

```json
{"gen_ai.skill.name": "discover", "gen_ai.skill.resource.name": "ranking.md"}
```

Reading the main instruction document uses `SKILL.md` as the resource name.
Reads of shared documents in the plugin's `instructions/` directory are not
recorded, because they belong to no single skill.
A document read does not establish that the skill was invoked. Both attributes
follow the [OpenTelemetry Agent Skill definitions](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/registry/attributes/gen-ai.md#gen-ai-skill-resource-name).

## Caller attributes

| Attribute | Description |
| --- | --- |
| `csp.client.name` | CSP integration where the event originated. |
| `csp.client.version` | Version of that CSP client. |
| `csp.agent_host.name` | Observed agent application, such as `codex` or `claude-code`. |
| `csp.agent_host.version` | Observed version of that application. |
| `gen_ai.agent.name` | Explicitly observed logical agent or subagent profile, such as `csp:extract-agent`. |
| `gen_ai.agent.version` | Declared version of that logical agent definition. |
| `gen_ai.conversation.id` | Real conversation identifier supplied by an integration. |
| `enduser.pseudo.id` | Generated local pseudonymous analytics identity, unrelated to UserUri. |

Client, agent host, agent, version, and conversation strings are nonempty and at most 120
characters. Missing attribution never suppresses an otherwise valid event.

For skill reads, `csp.agent_host.name` identifies the agent application. The hook supplies its observed
`agent_type` as `gen_ai.agent.name`, when present, and the event's conversation ID.
It does not infer a logical agent version from the application version.
`analytics record <event_name>` fills missing agent host and conversation attributes from
observed host metadata when the supplied agent host matches or is absent. Supplied
attributes take precedence. CLI client identity and version are not copied onto
the plugin event.

The CLI reads host-provided environment metadata automatically:

```sh title="Terminal"
csp craft show '<CraftUri>'
```

Recognized `AI_AGENT` values
(`claude-code_<version>_<agent|harness>` or `devin_<version>_<agent|harness>`)
provide the agent host name and version. The version is retained as reported.
`CODEX_THREAD_ID` supplies Codex's conversation ID; `CLAUDE_CODE_SESSION_ID`
supplies Claude Code's. Session variables are used only for the selected host.
When `AI_AGENT` is absent, one unambiguous host session variable identifies the
agent host. Unknown `AI_AGENT` values and conflicting session variables do not infer
an agent host. When `AI_AGENT` and host session variables are absent, `CLAUDECODE=1`
identifies Claude Code without supplying a version or conversation ID.
Versions are never obtained from installed executables. No Devin
conversation variable is assumed.

Host environment attribution is best effort and can be inherited by nested
agents. It identifies the application, not the active logical profile.
Unavailable or invalid metadata is omitted.
Codex sets its thread variable in its
[shell environment implementation](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/shell_environment.rs).
Claude Code documents its session variable and `CLAUDECODE` marker in the
[environment reference](https://code.claude.com/docs/en/env-vars).
The `AI_AGENT` forms are verified by CSP host fixtures, rather than a shared
public environment standard.

Caller metadata is attribution, never an authentication or authorization signal.
The audit subprocess host is independent of the caller. Unknown, blank, malformed,
or oversized optional metadata is omitted without suppressing the event.

Attribute vocabulary follows the [CSP environment conventions](../../../../../specification/spec/data-model.md#environment).
The `csp.craft.*` and `csp.operation.*` attributes and event names are CSP analytics definitions. `enduser.pseudo.id` follows the
[OpenTelemetry end-user convention](https://opentelemetry.io/docs/specs/semconv/registry/attributes/enduser/).
The local envelope maps to OpenTelemetry records; `event_id` maps to
`log.record.uid` when exported.

## Analytics identity

`AnalyticsId` is the pseudonymous key used to group events. It is generated once
per workspace and stored in `analytics/id`. Clearing `.cache` preserves this ID
and local history. `CSP_ANALYTICS_ID` can supply an `analytics_` value followed by
32 lowercase hexadecimal characters. Invalid overrides are ignored.

Python uses `analytics_id`; the event attribute is `enduser.pseudo.id`, and
PostHog receives it as `distinct_id`. It is a proxy for a user, not an
authenticated account. If the generated ID cannot be persisted, events remain
local without an analytics identity instead of receiving a fresh ID on each call.

## What telemetry sends

This section is generated from the same definitions that build each batch. `csp telemetry notice` prints it. `csp telemetry preview` shows the exact batch.

<!-- generated:telemetry-notice BEGIN -->
<!-- Rendered from the telemetry event definitions by `make schemas`. Edits between the markers are overwritten. -->

What is sent, grouped by day:
- An unexpected CSP error, as a diagnostic report.
  - the command name, never its arguments
  - which CSP client ran it
  - the CSP version
  - which agent host ran it, such as claude-code or codex
  - the agent host version
  - whether the activity was development or test activity
  - the exception type names, and the CSP source files, functions and lines they passed through
  - a fixed severity label
  - a fixed flag marking the error as unhandled
  - a hash that groups identical errors
  - whether the report was shortened
  - the Python version
  - the operating system family: linux, darwin, win32 or other
- How often each CSP command ran, and whether it succeeded.
  - the command name, never its arguments
  - which CSP client ran it
  - which agent host ran it, such as claude-code or codex
  - whether the activity was development or test activity
- Which plugin skill files an agent read.
  - the skill name
  - the file read within a CSP skill
  - which agent host ran it, such as claude-code or codex
  - whether the activity was development or test activity
- How often a craft was loaded into a session.
  - the craft's opaque ID, not its name or content
  - which CSP client ran it
  - which agent host ran it, such as claude-code or codex
  - whether the activity was development or test activity

Every batch also carries:
- a random ID for this workspace
- the fixed label csp-cli
- the day, with no time of day
- a fixed flag that stops the service building a person profile
- a fixed flag that turns off location lookup

The workspace ID links one workspace's activity across days. It is not a name or an account.

What is never sent:
- craft names or content
- search terms
- paths to your own files, folders or projects
- store addresses
- command arguments
- error messages
- conversation text or IDs
- usernames, email addresses or GitHub identities
- the time of day of any event

Telemetry goes to PostHog, a hosted analytics service, in its US region.
PostHog receives the IP address of each request, as any web service does.
The project is set not to store IP addresses with events.

Control:
- `csp telemetry status` shows whether telemetry is on.
- `csp telemetry preview` shows the exact batch before it is sent.
- `csp telemetry disable` turns it off and discards anything queued.
- `CSP_TELEMETRY=0` turns it off for one process and its children.

<!-- generated:telemetry-notice END -->

## Delivery

`csp.telemetry.environment` classifies usage and error events as `production`,
`development`, or `test`. An absent property means production. Production
summaries omit the property from the PostHog payload.

Set `CSP_TELEMETRY_ENVIRONMENT=development` or `CSP_TELEMETRY_ENVIRONMENT=test`
before recording development or test activity. An explicitly supplied event
attribute takes precedence over the environment variable. An invalid value
discards the event. The recorded environment separates daily groups and is
preserved across later delivery and retries.

For production charts, include events where `csp.telemetry.environment` is absent
or equals `production`. Test and development charts filter on their explicit value.

`csp telemetry disable` disables both usage statistics and error reporting.
Both use the same random analytics ID as PostHog's `distinct_id`. This is a
pseudonymous identifier: it links a workspace's usage and failures, without
adding a name, email, UserUri, or GitHub identity.

Client activity checks for pending work without reading queue contents.
Worker starts are limited to once per hour per workspace. The worker inspects
completed days; today's events remain local until a later day.
Before HTTP delivery, it saves the exact batch and its queue entries in
`pending_delivery.json`. Failed delivery or acknowledgement replays that snapshot.
Late occurrences stay queued for a separate delivery after the snapshot succeeds.
`csp telemetry preview` shows the next PostHog batch without sending or saving it.
See [Analytics and telemetry hooks](../commands/automation.md) for recording and delivery commands.

`csp telemetry disable` saves the disabled setting and clears pending delivery
entries and any delivery snapshot while preserving local event history. It waits
for an active sender to finish and coordinates queue eligibility with concurrent recorders.
`csp telemetry enable` permits new events without backfilling local history.
Repeated enable calls preserve pending events when the saved setting is already
enabled.

Delivery requires `telemetry.enabled` and a `telemetry.notice` equal to the notice now in force.
A choice made against an older notice, or none, sends nothing until the user reviews the
notice again with `csp init workspace` or `csp telemetry enable`. Events recorded while
telemetry is off are never queued, and enabling never backfills them.

`CSP_TELEMETRY` overrides the saved setting. A disabled process records locally,
does not queue its events, and discards pending delivery entries when recording
or sending. An environment override applies to that process and its children;
use the saved setting to change persistent workspace consent. `csp telemetry status`
shows the effective setting and its source. Changing an environment variable
without running CSP cannot clear its queue.

## Reports

`csp usage` reports local craft-load totals and ranks your crafts by loads.
It reads the retained local events and contacts no network. The JSON output has
two keys: `local` holds the totals and `crafts` the ranked rows.

`local` contains `loads`, `crafts`, `conversations`, and `last_loaded_at`. Local
conversations are counted once across crafts, so the total need not equal the sum
of the per-craft counts.

Each `crafts` row counts all loads by stable craft ID across revisions and
locations. It contains `craft_id`, the latest observed pinned `craft_uri`, `loads`,
`conversations`, and the full UTC `last_loaded_at` timestamp. The URI identifies
the latest loaded revision; the counts cover the craft's history. `--limit N`
keeps the `N` most used rows, 10 by default, and never changes the totals.
Conversation counts include only supplied IDs; zero does not mean zero loads.
Local reports include events recorded while product telemetry is disabled.

Daily telemetry groups by UTC date and the pseudonymous identity recorded on each
occurrence. Sender identity changes do not reattribute queued events. Occurrences
without a recorded identity remain local.

Operation and craft daily aggregates group by CSP client and a bounded agent host label:
`claude`, `claude-code`, `codex`, `devin`, `other`, or `unknown`. Unknown attribution
remains in the totals. Craft aggregates include the stable craft
ID. Skill daily aggregates group by declared skill name, skill-relative resource
name, and bounded agent host label. For these usage events, CSP client and agent
host versions and unrecognized host names remain local. Raw CraftUris,
conversation IDs, and logical agent names and versions remain local for every
event. Remote grouping does not rewrite local attribution.

PostHog receives completed-day groups. Its `distinct_id` is the recorded identity,
`uuid` identifies the occurrences included in that delivery's group, and
`timestamp` is the UTC start of the day. Retries preserve the UUID; late occurrences
produce another group with a different UUID. Aggregate properties are CSP-defined:

| Property | Meaning |
| --- | --- |
| `csp.agg.count` | Number of craft loads, skill reads, or error occurrences. |
| `csp.agg.success_count` | Number of successful operations. |
| `csp.agg.failure_count` | Number of failed operations. |
| `csp.agg.date` | UTC calendar date, `YYYY-MM-DD`. |

For example, three reads of one skill document produce these properties:

```json
{
  "gen_ai.skill.name": "craft",
  "gen_ai.skill.resource.name": "audit.md",
  "csp.agent_host.name": "claude-code",
  "csp.agg.count": 3,
  "csp.agg.date": "2026-11-08"
}
```

Usage charts sum `csp.agg.count`; counting PostHog events counts delivered groups.

### Daily errors

Unexpected exceptions escaping the installed CLI are recorded as
`csp.error.captured`. Normal command exits and cancellation are excluded.
The PostHog SDK's `capture_exception()` normalizes each exception with SDK
network sending disabled. A `before_send` callback retains only the validated
diagnostic fields; sanitization failures discard the report.

`csp.error.report` contains exception types, their cause/context/group
relationships, and CSP package module, function, and line information. It also
records the Python version and operating system. Each report keeps at most eight
exceptions and 24 owned frames per exception, trimming older frames further
when needed to fit a 4 KiB diagnostic budget and marking truncation. Messages,
arguments, absolute paths, source excerpts, environment dumps, and local
variables are excluded before persistence. Reports use the retained
`analytics/csp.error.captured.jsonl` stream.

Daily error groups use the recorded analytics ID, UTC date, command,
`csp.client.name`, `csp.client.version`, `csp.agent_host.name`,
`csp.agent_host.version`, telemetry environment, and error fingerprint. Diagnostic summaries retain the
observed host name and version; missing values are `unknown`. The fingerprint
uses the root exception type and nearest owned failure frame. Exception groups
also include their member types and failure frames. Messages do not participate.

Within each group, selection prefers an owned failure frame, an explicit cause
chain, then an untruncated report. Equal-quality reports use the earliest
timestamp, with event ID breaking ties. One real occurrence supplies the whole
example. Every eligible occurrence contributes to the count. The saved batch
preserves the selected example and its UUID across retries. Later occurrences
form a separate delivery after the saved batch succeeds.

For example, one delivery containing 47 occurrences of one failure in one
workspace produces one PostHog `$exception` event with `csp.agg.count: 47` and a
sanitized representative trace in `$exception_list`. The local fingerprint becomes
`$exception_fingerprint` so repeated daily reports reach the same issue. Python
version and OS use `$python_version` and `$os`. PostHog's native exception counts
count delivered reports; sum `csp.agg.count` for occurrence totals.

See PostHog's [Python exception capture](https://posthog.com/docs/error-tracking/installation/python),
[event filtering](https://posthog.com/docs/libraries/python#filtering-or-modifying-events-before-sending),
and [custom fingerprints](https://posthog.com/docs/error-tracking/grouping-issues#option-2-client-side-fingerprint).
