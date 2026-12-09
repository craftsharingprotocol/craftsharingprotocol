---
title: "Analytics and telemetry hooks"
---

# Analytics and telemetry hooks

Record events and trigger telemetry delivery.

## `csp analytics record`

Record one analytics event, from outside the CLI process.

For callers that cannot import ``csp``, such as Claude Code plugin hooks.
The event is always stored locally; it is queued for telemetry only if
telemetry is enabled.

Attributes are validated against the event definition, which rejects unknown keys
and out-of-range values. This is a typed ingestion point, not a passthrough.
Missing agent host and conversation attributes use observed host metadata when
it matches the supplied agent host. Supplied attributes remain authoritative.

Deliberately agent-neutral: it takes properties, never an editor's event
payload. Knowing the shape of a Claude Code hook event is the hook's job, so
that coupling stays in ``implementations/plugins/`` and CSP does not gain a dependency
on one agent's schema.

```
csp analytics record [OPTIONS] EVENT_NAME
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `EVENT_NAME` | **Required.** Canonical event name, such as csp.skill.read. |

## Options

| Flag | Description |
| ---- | ----------- |
| `--payload` | JSON object of event attributes, or '-' to read it from stdin. [default: `-`] |

## `csp telemetry send`

Send the next completed-day usage and error batch and acknowledge it.

Today's events are held until the day ends. Failed delivery leaves pending
events queued for retry. --background starts a worker without waiting for
the network. A run with nothing pending is success.

```
csp telemetry send [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--dry-run` | Report what would be sent; send and drain nothing. |
| `--background` | Start a delivery worker and return immediately. |
