# CSP Servers

Register or remove the backends that serve stores.

## Sandbox

`csp servers add` starts the backend to check it, so a sandbox can block it. Follow [the shared sandbox procedure](../../instructions/sandbox.md). `csp servers list` starts nothing.

## Add a backend

1. **List registrations**: `csp servers list --output json`. Add `--store-uri <StoreUri>` to find those that already serve a location. Preserve every existing registration.
2. **Choose the backend**: Use the one the user names. If several could serve the intended location, ask which. If none is configured, ask which provider and location to use. Never choose a provider because of the requested audience.
3. **Check only that backend**: Read [the registration reference](../../references/workspace/servers.yml.md) and `csp servers add --help`. Verify the backend's executable, credentials, and required options, and nothing for other backends.
4. **Register**: Confirm the exact command with the user, then run:

   ```bash
   csp servers add <backend> <backend-options> --output json
   ```

   Repeat `--host` for several GitHub hosts. A file backend needs `--root` for each trusted directory.
5. **Report conflicts**: If an existing registration of the same name differs, keep it and report the difference for the user to review.

For a custom backend, confirm its executable and trusted URI prefixes before editing `servers.yml`.

## Remove a backend

Removing a registration deletes its entry from `servers.yml`. It does not delete the backend, its stores or any craft.

1. **List registrations**: `csp --output json servers list`. Show the names and schemes. If the user didn't name one, ask them to pick. Preserve every other registration.
2. **Remove**: Confirm the registration name, then run:

   ```bash
   csp --output json servers remove <name>
   ```

3. **If it refuses**: The error lists active sources or destinations that the registration serves. Removing it would leave them without a backend. Offer two choices and let the user decide:
   - Stop using those stores first with `csp store sources remove <StoreUri>` or `csp store destinations remove <StoreUri>`, which keeps their entries, then run the removal again.
   - Remove the registration anyway with `--force`, only when the user explicitly chooses it. The stores stay configured but cannot be reached until a backend serves them again.

   Never remove memberships or add `--force` without the user's choice.

The draft store does not block removal of its file-backend registration, because CSP starts the file backend itself for it. Other active file stores served by the registration still block removal.

## Identity

A backend that supports identity discovery can supply the user's identity:

```bash
csp config whoami --host <identity-host> --output json
```

Otherwise ask the user for a canonical `host/username`. Set the approved
`user_uri` in the backend registration for a default or in the store entry
for an override. Preserve identities on other registrations and stores.

A backend failure must be reported and resolved before using that backend. It never prevents local draft work.
