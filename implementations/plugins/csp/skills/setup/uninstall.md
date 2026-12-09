# Remove CSP

Reverse `csp init`: move the local CSP workspace to a backup. Run this only when
the user explicitly asked to remove CSP. Never start it from a hint, a failure
or another skill. It never changes a remote store.

## Environment

Run `csp config get --output plain` and retain its paths. Stop on a nonzero exit.

## Process

1. **Survey** -- Run `csp --output json store list`. Show every store with its alias and whether it is a source, a destination, trusted or the draft store.
2. **Stores** -- Tell the user that uninstall does not delete, archive or change any store. Other people may read or publish to them. Ask what they want to do about each listed store: nothing, or handle it themselves with their host's own tools (for example `gh repo delete` for a GitHub repository). Offer no deletion command to run for them.
3. **Confirm** -- Compute the backup name with `date +%Y%m%d`, then use `AskUserQuestion` to state exactly what will happen before doing anything:
   - `<csp.home>/` will be renamed to `~/.csp.bak.<date>` (e.g. `~/.csp.bak.20260306`) (all data preserved)
   - No store will be changed.
   - Ask the user to confirm (yes/no). Stop if declined.
4. **Teardown** -- `bash ${CLAUDE_PLUGIN_ROOT}/scripts/uninstall_teardown.sh`
5. **Report** -- Say where the backup is and list the stores that remain. Run `claude plugin uninstall csp` to fully remove the plugin.
