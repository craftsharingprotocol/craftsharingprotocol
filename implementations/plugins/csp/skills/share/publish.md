# Publish Workflow

Publish one reviewed copy of a craft to one or more selected stores. The craft is either a draft or a craft copied from another store. Its source never changes. Once a draft's cleaned copy is published, the draft is deprecated in favor of it. A copied craft's source belongs to its store and is left as it is.

## 1. Choose the store

If the invocation gave two or more arguments, every argument after the craft is a destination store (see the parent skill's "Select crafts" step). Treat those stores as selected and skip recommendation. If it gave one argument and that argument identifies a configured store (alias, StoreUri, or URL), treat it the same way. If the user explicitly supplied a destination by other means, treat it as confirmed too. The CraftUri names the craft, not a destination.

Otherwise read configured destinations:

```bash
csp store destinations list --output json
```

Use destination `uri` and `alias` values as candidates. For a copy, exclude the source store. If no candidate remains, hand off to `/csp:connect` to set up a publishing store, then return here. Registration does not grant backend access; surface publication errors.

Resolve each candidate following [the shared metadata procedure](../../instructions/store-metadata.md#remote-stores). Read [the share-store rubric](../../rankers/share-store.md) and apply it to the craft and destination metadata. Stop if it cannot be read. Recommend by demonstrated fit; history and defaults are tie-breakers.

Present the recommended destination or destinations and a concrete reason, with relevant alternatives. Prepare a copy for a clear recommendation without a separate destination confirmation. Ask the user to choose first when fit is ambiguous. Resolution failures are unknown fit. Preparing a copy does not authorize publication.

## 2. Clean

```bash
csp craft clean <CraftUri> --store <StoreUri> [--store <StoreUri> ...] --output json
```

Follow [the shared clean procedure](../../instructions/clean.md). Repeat clean from the original CraftUri when answering its questions.

## 3. Audit

Run `csp craft audit <craft_path> --output json` following [the shared audit procedure](../../instructions/audit.md#share-and-revise). Report a blocked verdict with its findings and stop.

## 4. Review

Read the prepared `CRAFT.md` and supporting files. Present one compact review:

- Craft title, each destination name and StoreUri, and the concrete reason each fits.
- Who can read: explain each `destinations[].store_audience.scope` using the [audience definitions](../../instructions/store-metadata.md#remote-stores) and the actual selected stores. A missing observation is unavailable, never owner-only access. Equal scopes do not establish equal recipients.
- Substantive prepared changes and clean findings, using the CLI's `changed_files`. Never repeat secret values. List local preference keys when present, without their values.
- Every clean `warnings` entry, word for word.
- The audit result and warning findings. Say checks passed, not that automated checks prove safety.
- The full prepared craft, shown verbatim: the complete `CRAFT.md` and every supporting text file, so the user can read exactly what would be published and judge whether it is safe. For a binary or very large file, give its path, size and digest and offer to show more.
- Accessible paths to the exact prepared files. For a copy, include `source_uri`.

Ask once whether to publish these exact bytes to every listed destination. Approval applies to `revision`, the complete destination list, and their reviewed sharing conditions. A rejection stops here. If the user requests edits or another destination, prepare, audit and review again before publishing.

## 5. Publish

```bash
csp craft publish <craft_path> --store <StoreUri> --approved-revision <approved revision> --output json
```

Run it once for each selected destination, always using the same `craft_path`. Confirm each returned `revision` equals the approved digest. The CLI retains the copy until all selected destinations succeed and records progress outside the publishable files. Report per-store successes and failures. Never claim rollback of a successful store when another fails. For a copy it records `source_uri` as the publication's source, so do not pass `--source`.

- `Publishing declined`: report the saved reason from the message and stop. The source stays as it is.
- `Audit required`: the working copy changed after the audit. Clean it again from step 2.
- `not audited for`: `craft_path` is not a working copy prepared for this store. Clean it again from step 2.
- `does not cover`: the recorded audit was not run on this copy for this store. Audit `craft_path` again from step 3.
- Sharing questions remain, the preparation review is missing, or sharing conditions changed before an initial attempt: return to clean, resolve questions, audit and obtain fresh approval.
- `AlreadyExists`: the destination already has this craft. Report it and stop. The source stays as it is. For a draft, an earlier share may have published it and failed to retire it: retire the draft only with the retry command that share reported, because its `--expected-index-digest` refuses a draft that changed after it was published. Refreshing an existing copy is not supported yet.
- Already published to this destination: report the recorded success and continue with remaining destinations.
- A retryable error: the publication may or may not have been applied. Keep the copy and tell the user that running the identical command again is safe. If sharing conditions changed, the retry checks for the exact published revision without sending a write.
- A pending publication cannot be confirmed after sharing conditions changed: review and report every destination's result, including any uncertainty. If the user approves replacing the pending copy and its local publication record, return to step 2 with `--replace-pending` for any remaining destinations. Audit and obtain fresh approval before publishing.
- A progress or cleanup warning with exit 0 means that store was published. Report the warning and inspect before retrying.
- Anything else: report it and stop. The source stays as it is.

A copy is complete here. Go to step 7.

## 6. Retire the draft

Drafts only, after every selected destination succeeded. Partial publication leaves the draft active. The craft id is the fragment of the draft CraftUri, after `#`. Use the first selected destination as the replacement, report all published locations, and use its `store_uri` from the clean result:

```bash
csp craft deprecate <draft CraftUri> \
  --expected-index-digest <draft_index_digest> \
  --reason "Published to <destinations[0].store_uri>" \
  --replaced-by <destinations[0].store_uri>#<craft id> --output json
```

A `PreconditionFailed` error means the draft changed after it was cleaned. Report that the craft is published and the draft is still active. For any other failure, report that the craft is published and the draft is still active, and give the exact command above as the retry.

## 7. Report

Give each destination's result, published CraftUri and the shared digest. Preserve the working copy and report its path when any destination is unfinished. For a draft, say whether it was deprecated. For a copy, give the `source_uri` it was copied from.
