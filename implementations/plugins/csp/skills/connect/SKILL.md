---
name: connect
description: Connects CSP to stores and the backends that serve them. Searches for stores, adds, trusts or removes sources, registers publishing destinations, saves or deletes store entries, sets up or creates a publishing store, and registers or removes backends and records identities. Triggers on "add a store", "add a source", "trust this store", "find a store", "set up a publishing store", "create a store", "register a backend", "csp store", "csp servers".
argument-hint: "[search | sources | destinations | set up | create | servers | identity] [StoreUri or backend]"
allowed-tools: Bash(csp store *), Bash(csp --output * store *), Bash(csp servers *), Bash(csp --output * servers *), Bash(csp config whoami *), Bash(csp --output * config whoami *), Bash(csp --output * config get*), Bash(csp schema get *), Bash(csp --output * schema get *), Bash(csp craft search *), Bash(csp --output * craft search *), Bash(csp config get --output plain), Read, Write, AskUserQuestion, exec, edit
---

# CSP Connect

Connect to the stores you search and publish to, and the backends that serve
them. A source is a store you search. A destination is a store you publish to.

| Intent | Procedure |
| --- | --- |
| Search for stores, add, trust, untrust or remove sources | [stores.md](stores.md) |
| Add or remove a publishing destination | [stores.md](stores.md) |
| Save a store entry, or delete an entry | [stores.md](stores.md#csp-store-add) |
| Set up a publishing store, or create a store | [stores.md](stores.md#set-up-a-publishing-store) |
| Register or remove a backend, or record an identity | [backends.md](backends.md) |

If the intent is unclear, give a one-sentence summary of what you can connect and ask what they want to do.

These changes affect what CSP trusts, where it sends content and which
executables it runs. Before changing source trust, publishing destinations,
backends, identities or store metadata, confirm the exact change unless the user
already specified it. Run read-only commands directly when requested.

## Related Skills

On unexpected failure, follow [the shared failure step](../../instructions/report-failure.md).
