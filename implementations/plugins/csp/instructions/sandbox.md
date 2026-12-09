# Sandbox (Shared Step)

The agent host may run commands in a sandbox that limits network access,
credentials, file writes and child processes. Run every CSP command as the host
runs it. Never request a sandbox bypass, such as `dangerouslyDisableSandbox`, and
never ask the user to turn the sandbox off.

## Commands a sandbox can block

| Commands | Why |
| --- | --- |
| `csp craft show`, `stage`, `audit`, `clean` | They fetch from a backend and run an isolated agent |
| `csp craft publish`, `update`, `deprecate`, `revisions revoke`, `search` with remote stores | They reach a store's backend |
| `csp store search`, `resolve`, `create`, `sources add`; `csp servers add` | They reach or start a backend |
| `csp init plugin` | It writes the host's settings file |
| `gh` | It reaches the issue tracker |

Local reads such as `csp config get`, `csp status` and `csp sessions list` need nothing more.

## Confirm the sandbox

A sandboxed shell sets a marker variable. Read only that variable. Never print
the whole environment, because it can hold credentials.

| Host | Check | Sandboxed shell |
| --- | --- | --- |
| Claude Code | `printenv SANDBOX_RUNTIME` | prints `1` |

The marker shows whether this shell is sandboxed. It does not show why a command failed.

## Preflight

Before the first command from the table above in a workflow, check once. Do not repeat it for each command.

1. Run the check above. If the host is listed and the marker is unset, no sandbox is active in this shell. Skip the rest.
2. Otherwise run `csp status access --output json`. It lists `workspace-write`, `backend:<name>`, `store:<name>` and `agent-spawn`. Each has `ok`. A failed one also has a `failure` class (`network`, `permission`, `read_only_fs`, `process_start` or `other`) and an `error`. A `store:<name>` check appears only when no single backend serves that store.
3. Exit 0: continue.
4. Exit 1 with that report: decide which failed checks the workflow needs.

   | Check | The workflow needs it when |
   | --- | --- |
   | `workspace-write` | always |
   | `backend:<name>`, `store:<name>` | a store the workflow reads or writes is served by that backend, or is that store |
   | `agent-spawn` | the workflow cleans or audits a craft |

   - If a needed check failed, stop before the workflow starts. Send one message that names every failed check with its class and error, and what to change. The user fixes it in their own terminal, then you continue.
   - Name any other failed check in one line and continue. If a later command needs it, follow the blocked-command steps below.
   - If you cannot tell whether the workflow needs a failed check, name it and ask.
   - Class `other` is not an environment limit. Report it as an error.

   What to change on Claude Code:

   | Failed check | Change |
   | --- | --- |
   | `workspace-write` | Run `csp init workspace`, then `csp init plugin`, in a terminal outside the agent. The second command grants the workspace write access in the Claude settings. It refuses to run before the first. |
   | `backend:<name>` with class `network` | Add the host the error names to `sandbox.network.allowedDomains` in the Claude settings. |
   | Any other check | No known grant. Report the error. |
5. Exit 1 without the report: the command itself failed. Report the error and stop.

The handling below stays as the backstop for a command that fails after a clean preflight.

## When a command is blocked

A blocked command usually fails with a network, connection, credential,
permission, read-only file system or process start error. A permission prompt
the user declined, or one the host refused without asking, is a block too.

1. Stop the workflow at that step. Do not retry the command in another form.
2. Tell the user which step was blocked and quote the error. Run the check above
   in a new command, then say what it shows:
   - The marker is set: a sandbox is active in this shell, so it may be the
     cause.
   - The marker is unset on a listed host: no sandbox is active in this shell.
     Report the error as it is and name no cause.
   - The host is not listed, or the check cannot run: say a sandbox may be the
     cause.
   Never state a cause as fact. Only the error shows what failed.
3. Decide whether the command may have changed anything:
   - **It cannot have:** a read, or a write that never started. A declined or
     refused permission prompt, a process that could not start, or a local file
     write the host refused means it never started. Give the exact command, with
     every argument filled in, for the user to run in their own terminal outside
     the agent.
   - **It may have:** a write that failed with a network or connection error.
     It may have reached its destination.
     - A CSP write, such as `craft publish`, `craft update`, `craft deprecate`,
       `craft revisions revoke` or `store create`: give the same command,
       unchanged. CSP writes are idempotent, so repeating it is safe. If the
       first attempt was applied, the repeat succeeds and changes nothing.
     - `craft create` mints a new ID on each run. Check the attempted Craft URI
       and revision before creating again.
     - `store sources add`: give `csp store sources list --output json`. A
       listed store was added.
     - A new issue or a comment: these can be duplicated. Check the exact
       object: `gh issue view <number> --repo '<repo>' --comments` for a comment,
       or `gh issue list --repo '<repo>' --state all --search '<title> in:title'`
       for an issue. A match shows it was applied. No match does not show it was
       not, because search is filtered and can be truncated or stale. Keep the
       outcome unknown, do not file again, and give the user the title and body
       to check by hand.
     - Anything else: keep the outcome unknown and report it.

     A check that fails, or returns nothing conclusive, keeps the outcome
     unknown.
4. Ask the user to share the output, and continue from it as if the command had
   run here.

Never work around a block. Do not edit settings, cache or store files by hand,
read fetched files to skip an audit, or switch to another backend or store.

A blocked command proves nothing about its target. A blocked audit is not a
verdict. A blocked search or resolve does not show a store is missing.
