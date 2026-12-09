---
name: share
description: Publishes drafts from the draft store, or copies a craft from one store to another, through the Craft Sharing Protocol. Also discards or restores drafts. Use when the user says "share this", "publish this craft", "copy this craft to", "discard this draft", "restore this draft", "csp share", or `/csp:share`, especially when the current conversation produced a draft with `/csp:capture`.
argument-hint: "[draft or CraftUri] [destination store ...]"
allowed-tools: Bash(csp craft audit *), Bash(csp --output * craft audit *), Bash(csp craft clean *), Bash(csp --output * craft clean *), Bash(csp --output * craft search *), Bash(csp --output * craft show *), Bash(csp --output * craft publish *), Bash(csp --output * craft deprecate *), Bash(csp --output * craft undeprecate *), Bash(csp craft declines list*), Bash(csp --output * craft declines list*), Bash(csp --output * store destinations list*), Bash(csp --output * store --server * resolve *), Bash(csp --output * servers list*), Bash(csp --output * status), Bash(csp --output plain config get*), Bash(csp craft search * --output json), Bash(csp craft show * --output json), Bash(csp craft publish * --output json), Bash(csp craft deprecate * --output json), Bash(csp craft undeprecate * --output json), Bash(csp store --server * resolve * --output json), Bash(csp servers list * --output json), Bash(csp store destinations list --output json), Bash(csp status --output json), Bash(csp config get --output plain), Bash(csp status access *), Bash(csp --output * status access *), Bash(printenv SANDBOX_RUNTIME), Read, Agent, AskUserQuestion, exec
---

# CSP Share

Publish one or more drafts, or copy a craft from another store. Prepare each craft once for all its selected stores.

## Environment

Resolve all paths from `csp_env` below. If empty, run `csp config get --output plain` via Bash; abort on non-zero exit.
<csp_env>
!`csp config get --output plain`
</csp_env>

Before the first command that reaches a store or runs an audit, run the preflight in [the shared sandbox procedure](../../instructions/sandbox.md#preflight). If the sandbox blocks a command, follow the same procedure.

## Select drafts

Two or more space-separated arguments are positional: the first is the craft, and the remaining arguments are destination stores (aliases, StoreUris, or URLs). [publish.md](publish.md) step 1 consumes them as destinations, never as craft text. A single argument is ambiguous: if it identifies a configured store, publish.md step 1 consumes it as the destination and no craft was supplied; otherwise treat it as the craft below.

The draft store is the store marked `draft: true` in `csp status --output json`. A CraftUri in the draft store names a draft. A CraftUri in any other store names a craft to copy.

1. Use the draft or CraftUri supplied by the user (per the above). Otherwise inspect the current conversation for a draft that was created or named for sharing, such as one `/csp:capture` returned. State the inferred draft and ask the user to confirm it.
2. If the conversation identifies no draft, run `csp craft search --store <draft store URI> --output json`. Exclude hits whose `deprecated` is not null and order them by `updated_at`. Offer the five most recent at most, with each one's name, kinds and description. Ask which draft or drafts to share.
3. Stop if there are no eligible drafts.

Read `csp craft declines list --publish --output json` before offering or preparing
crafts. Exclude candidates whose CraftId or exact revision digest has a publishing
decline. If the user names one, report its saved reason and stop. Never clear a
decline automatically.

A draft whose `deprecated` has no `replaced_by` was discarded. Clean and publish
refuse it. If the user names one, report its reason and offer to restore it.

## Discard or restore a draft

A draft the user does not want now needs no action. To discard one, read its
`index_digest` with `csp craft show '<draft CraftUri>' --output json`, confirm
the draft with the user, then run:

```bash
csp craft deprecate '<draft CraftUri>' --expected-index-digest '<index_digest>' --reason '<reason>' --output json
```

Never pass `--replaced-by` here. A discarded draft stays retrievable with
`craft show` and listed by `craft search --store <draft store URI>`. A canceled
share approval is not a discard. To restore a draft, read its current
`index_digest` with `craft show`, review the reason with the user, confirm the change, then run:

```bash
csp craft undeprecate '<draft CraftUri>' --expected-index-digest '<index_digest>' --reason '<reason>' --output json
```

## Share

Share each confirmed draft or copy by following [publish.md](publish.md), once per craft. This skill owns store recommendation, destination resolution, mandatory destination-aware cleaning, audit, review and publishing. Prepare a copy for explicit destinations or a clear recommendation. Ask early when selection is ambiguous. Obtain one final approval for the exact prepared bytes and complete destination list before any publication.

## Related Skills

On unexpected failure, follow [the shared failure step](../../instructions/report-failure.md).
