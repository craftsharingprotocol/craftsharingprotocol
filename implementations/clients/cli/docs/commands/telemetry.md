---
title: "csp telemetry"
---

# `csp telemetry`

Control product telemetry

```
csp telemetry [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`disable`](#csp-telemetry-disable) | Disable product telemetry and discard pending delivery entries. |
| [`enable`](#csp-telemetry-enable) | Enable product telemetry for new events, subject to CSP_TELEMETRY. |
| [`notice`](#csp-telemetry-notice) | Show what product telemetry sends and what it never sends. |
| [`preview`](#csp-telemetry-preview) | Show the exact completed-day PostHog batch without sending or draining it. |
| [`status`](#csp-telemetry-status) | Show the effective telemetry setting, its source, and pending event count. |

## `csp telemetry disable`

Disable product telemetry and discard pending delivery entries.

Local craft history is retained. CSP_TELEMETRY overrides the saved setting.

```
csp telemetry disable [OPTIONS]
```

## `csp telemetry enable`

Enable product telemetry for new events, subject to CSP_TELEMETRY.

Local history is never backfilled into the delivery queue.

```
csp telemetry enable [OPTIONS]
```

## `csp telemetry notice`

Show what product telemetry sends and what it never sends.

The text is generated from the code that builds each batch.

```
csp telemetry notice [OPTIONS]
```

## `csp telemetry preview`

Show the exact completed-day PostHog batch without sending or draining it.

Today's events stay queued until the UTC day ends. Disabled telemetry
produces no batch, even when local history exists.

```
csp telemetry preview [OPTIONS]
```

## `csp telemetry status`

Show the effective telemetry setting, its source, and pending event count.

```
csp telemetry status [OPTIONS]
```

See [Analytics and telemetry hooks](automation.md) to record events and send telemetry batches.
