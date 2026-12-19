# Install CSP

Set up the selected local workspace, then optionally configure Claude Code permissions. Use the current workspace selection. Include `--workspace <path>` on each command if the user selected another location.

## Check the CLI

Run `csp --version`. If the CLI is unavailable, use the installed plugin's `scripts/install_csp_cli.sh` and report any installer failure with its recovery details. Local setup needs no GitHub account or Git author identity.

Inspect the workspace without changing it:

```bash
csp init workspace --check --output json
```

Checks return `ready` and `findings`. Exit 0 means ready. Exit 1 with a valid report means findings need attention. Show their messages and suggested fixes. An unreadable configuration needs a user-reviewed repair before continuing; initialization does not repair it.

## Draft identity

Do not ask about the draft identity. Keep a saved identity. If none is saved, setup generates a local one. Pass `--draft-user-uri <identity>` only when the user supplied a canonical `host/username`, such as `github.com/alice`, or asked to change it.

## Telemetry

Run `csp telemetry notice` and show the user its full text. Ask whether to send it, with yes as the recommended answer. Pass `--telemetry` or `--no-telemetry` to `csp init workspace` to match the answer. Without either flag, setup keeps a saved choice made against the current notice and otherwise turns telemetry off. Run `csp telemetry status` first. When it reports the notice as reviewed, skip the question unless the user wants to change the choice.

## Claude Code integration

When running in Claude Code, ask whether to configure CSP's workspace permissions. This writes narrowly scoped Read/Edit and sandbox rules in the selected Claude settings. Other hosts manage their own plugin permissions, so skip this command there and use their native plugin setup.

Run `csp config get plugin.workspace_permissions.enabled` first. `False` means the user declined earlier, so skip the question unless they want to change the choice.

## Initialize

Run workspace setup first, adding `--draft-user-uri <identity>` only when the user supplied one, and the telemetry flag from the answer above:

```bash
csp init workspace --output json --telemetry
```

The result contains `success` and `steps`. Stop on failure, show the failed step's error and recovery details, and address it before retrying. Workspace setup creates the local draft store, configuration and vault directories. It preserves existing drafts, store selections and pending work.

If Claude Code integration was chosen, run:

```bash
csp init plugin --output json
```

This operation configures permissions for the existing workspace. It does not initialize a missing workspace. It writes the host's settings file, which a sandbox blocks. Follow [the shared sandbox procedure](../../instructions/sandbox.md). Handle its `success` and `steps` the same way.

If the user declined it, save the answer so later sessions do not report setup as incomplete:

```bash
csp config set plugin.workspace_permissions.enabled false
```

Save it only for an explicit no, never when the question was skipped or unanswered. Tell the user that `csp init plugin` configures the permissions later.

Check the selected setup with `csp init workspace --check --output json`, or `csp init plugin --check --output json` when Claude Code integration was chosen. The plugin check includes workspace findings.

## Optional team-store argument

Only when the user supplied a team-store URL, convert it to its canonical StoreUri. A fresh workspace has no backends, so make sure one serves it, then register it as a source.

1. **Check**: `csp servers list --store-uri <StoreUri> --output json`. If a backend is listed, go to step 3.
2. **Register the backend the URI needs.** Both backends ship with the CLI, so this only writes the registration. Before running anything, tell the user what you are about to do, for example: "No backend serves this store, so I'll register the GitHub backend for github.com, then add the store as a source with alias `team`." Follow [the shared sandbox procedure](../../instructions/sandbox.md), because registering starts the backend to check it.
   - `csp+https://<host>/...`: run `csp servers add github --host <host> --output json`. The URI names the host, so no extra approval is needed.
   - `csp+file://<path>`: confirm the exact trusted directory with the user, then run `csp servers add file --root <path> --output json`. The root is the store directory itself, never a parent.
   - Any other scheme: stop and point to [backends](../connect/backends.md).
3. **Register the source**, adding `--alias <alias>` only if supplied:

   ```bash
   csp store sources add <StoreUri> --output json
   ```

The argument authorizes source registration and the one backend registration above. Preserve existing backends, membership, aliases and trust. Report a failure with its recovery details. Publishing destinations and other backends can be configured separately with [connect](../connect/SKILL.md).

## Report

Report the workspace location, read from `csp config get csp.workspace --output plain` with the same global options as the setup commands. Read the draft identity from `csp config get --output plain` (`draft_store.user_uri`) and report whether it was kept, generated or supplied. Report any backend registered and the source added, with its alias. Also report which host integration was configured or skipped, and any unresolved findings. Do not claim the plugin is ready when only the workspace was initialized.

For next steps, offer [setting up a publishing store](../connect/stores.md#set-up-a-publishing-store), [capturing a craft or reviewing existing sessions](../capture/SKILL.md), or [sharing a craft](../share/SKILL.md). Run those workflows only when requested.
