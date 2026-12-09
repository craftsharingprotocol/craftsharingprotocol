---
title: "csp sessions"
---

# `csp sessions`

Manage sessions

```
csp sessions [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
| ------- | ----------- |
| [`list`](#csp-sessions-list) | List the sessions your agent hosts keep, with content revisions and mining... |
| [`search`](#csp-sessions-search) | Search readable text in the session transcripts your agent hosts keep,... |
| [`show`](#csp-sessions-show) | Read a session or its hints without reconstructing transcript paths. |
| [`mark-processed`](#csp-sessions-mark-processed) | Finish reviewing all session candidates, including intentionally saving none. |
| [`attribution`](#csp-sessions-attribution) | Show attribution for crafts used in the current turn. |

## `csp sessions list`

List the sessions your agent hosts keep, with content revisions and mining state.

A session is completed once its transcript has not changed for 15 minutes.

```
csp sessions list [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--unprocessed` | Only completed sessions whose current content has not been mined |
| `--has-hints` | Only sessions with parsed assistant craft hints |
| `--limit` | Maximum sessions, newest activity first [default: `20`] |

## `csp sessions search`

Search readable text in the session transcripts your agent hosts keep, including tool results.

Transcripts are read where the host keeps them. Nothing is copied.
Five snippets per session are shown, with counts for further matching lines.
Line numbers refer to JSONL conversation records in the returned path (a Devin
export is converted first). A result_limit notice appears when another
matching session is omitted.

```
csp sessions search [OPTIONS] PATTERN
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `PATTERN` | **Required.** Case-insensitive regular expression |

## Options

| Flag | Description |
| ---- | ----------- |
| `--files-only` | Print matching transcript paths without excerpts |
| `--unprocessed` | Search only completed sessions whose current content has not been mined |
| `--limit` | Maximum matching sessions to return, newest first [default: `20`] |

## `csp sessions show`

Read a session or its hints without reconstructing transcript paths.

```
csp sessions show [OPTIONS] SESSION
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `SESSION` | **Required.** Full session ID or unambiguous substring |

## Options

| Flag | Description |
| ---- | ----------- |
| `--hints` | Show parsed craft hints instead of the conversation |

## `csp sessions mark-processed`

Finish reviewing all session candidates, including intentionally saving none.

Changed content requires another review. Saving one craft does not finish a session.

```
csp sessions mark-processed [OPTIONS] SESSION
```

## Arguments

| Name | Description |
| ---- | ----------- |
| `SESSION` | **Required.** Session reviewed for craft extraction |

## Options

| Flag | Description |
| ---- | ----------- |
| `--revision` | **Required.** Revision returned by list or show for the content reviewed |

## `csp sessions attribution`

Show attribution for crafts used in the current turn.

Each line names the craft, its credited creator, and the store it came from.
Prints nothing when no craft was used this turn, or when the transcript is
unreadable or has no prompt to mark where the turn began.

```
csp sessions attribution [OPTIONS]
```

## Options

| Flag | Description |
| ---- | ----------- |
| `--session-id` | **Required.** Agent session to report on. |
| `--transcript` | **Required.** Path to the session's raw transcript. |
