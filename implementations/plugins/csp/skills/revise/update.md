# Update a published craft or a draft

Publish a new revision of a craft in its own store. The revision is cleaned for
that store's readers and audited before anyone can read it, because an edit can
add secrets or details the readers should not see.

Editing a craft or a draft always means these six steps, run on the craft's
CraftUri. The staged working copy is scratch space for the edit, not the craft.
Nothing changes in the craft until step 6 runs `craft update`, so never stop
after editing the copy. Do not edit store folders, or a copy that `craft clean`
prepared for sharing. To change a draft, update it here.

A draft follows the same steps. The draft store has no other readers, so its
clean runs no agent and the audit is skipped.

If the sandbox blocks a command, follow
[the shared sandbox procedure](../../instructions/sandbox.md).

## 1. Stage a working copy

Use the latest revision from the craft's search hit, or the revision the user names:

```bash
csp craft stage '<CraftUri>@<revision>' --output json
```

It audits a published revision before copying it. A blocked audit
or a fetch failure stops the update: report it. Retain its `craft_path` as
`edit_path`, and retain `base` and `index_digest`. The copy's `CRAFT.md` holds
only known metadata fields. CSP restores the others when it cleans the copy.

`edit_path` is the one temporary folder for this update. You edit it, clean
prepares it in place, and a successful update deletes it.

If the craft already has a working copy, `stage` stops and names it with the
revision it came from. Continue in that copy only when that revision is still
the craft's latest. If the craft has moved on, the copy is outdated: its edits
cannot be published. Pass `--replace` only after the user agrees to discard the
copy, and make the edits again.

## 2. Edit

Make the user's requested changes in `edit_path`, and nothing else. Keep `id`
and `creator` as they are. Leave `provenance` to CSP: each clean rebuilds it from
`base`. Do not add new top-level fields to `CRAFT.md`. Clean refuses an edit that
adds or changes an unknown field.

## 3. Clean

```bash
csp craft clean --path '<edit_path>' --base '<base>' --store '<StoreUri>' --output json
```

`<StoreUri>` is the craft's own store, the part of its CraftUri before `#`.
Follow [the shared clean procedure](../../instructions/clean.md). Clean refuses
a copy with no changes from `base`. It prepares `edit_path` in place, adding the
manifest and one `revised` event, and returns that folder as `craft_path`.
Retain its `revision`. A failed clean gives the folder back as you edited it.

## 4. Audit

Skip this step for a draft. Otherwise run `csp craft audit <edit_path> --output json` following
[the shared audit procedure](../../instructions/audit.md#share-and-revise).
Report a blocked verdict with its findings and stop.

## 5. Review

Present one compact review:

- The craft name, its CraftUri and the store's readers, from `destinations[].store_audience.scope`.
- Every path in `changed_files`, and what changed in each. Never repeat secret values.
- Clean findings and every `warnings` entry, word for word.
- The audit result and warning findings. A draft has none.

Ask once whether to publish these exact bytes as the craft's next revision.
Approval applies to `revision`. A rejection stops here. For further edits,
change `edit_path` again and continue from step 3. Earlier edits and the clean's
changes are kept. The next clean still records one `revised` event.

## 6. Update

```bash
csp craft update '<CraftUri>' --path '<edit_path>' --approved-revision '<approved revision>' --expected-index-digest '<index_digest>' --output json
```

The CLI refuses bytes that differ from the approved digest. Report the new pinned
CraftUri.

A successful update removes `edit_path`, because it is based on the revision just
replaced. Stage the new revision to edit the craft again.

- A conflict means the craft changed after staging. Tell the user. The edits
  were made against an older revision. To apply them to the new one, stage it
  with `--replace` once the user agrees to discard the copy, and make the edits
  again.
- A retryable error, such as `Unavailable`, an internal error or a lost
  connection: the update may or may not have been applied. Tell the user that
  running the identical command again is safe.
- Any other failure: report it and stop.
