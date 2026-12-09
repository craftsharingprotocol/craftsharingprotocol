# Delete a published craft or one revision

Remove a whole craft with every revision, or the files of one revision, from its
store. This cannot be undone. Run it only when the user asks to delete, for one
craft or one revision at a time. Never delete several in one run.

If the sandbox blocks a command, stop. Quote the error and give the user the
exact command to run in their own terminal. Do not retry it, and do not change
settings to get around the block.

## 1. Choose what to delete

Revoking and deprecating leave content retrievable. Deleting removes it.

| The user's problem | Use |
| --- | --- |
| The craft is wrong or out of date | Deprecate it, naming a replacement if there is one |
| One revision is bad, but harmless to keep | Revoke that revision |
| One revision holds a secret or private data, and the craft is otherwise fine | Delete that revision |
| The whole craft holds a secret or private data, or must not be retrievable | Delete the craft |

If the user needs less than a deletion, return to the steps in
[SKILL.md](SKILL.md). Otherwise note which deletion this is, a craft or a
revision, and continue. For a revision, the target is the pinned URI
`<CraftUri>@<revision>`. Ask which revision if the user did not say.

## 2. Read its Craft index

```bash
csp craft show '<CraftUri>' --preview --file CRAFT.md --output json
```

Retain `index_digest` and `index`. Stop if the craft is a draft. Drafts
are not deleted here.

The read returns the craft's text, and the reason for deleting may be that the
text holds a secret. Never repeat, quote or summarize that text. Use only the
name, the CraftUri and the state.

If the read is refused, follow the [Craft index
instructions](SKILL.md#2-read-its-craft-index) to obtain `index_digest`
and `index`. Stop and report any failure that leaves that state unavailable.

## 3. Replace the default revision first (a revision only)

`index.default_revision_digest` identifies the revision selected by an unpinned read. The default revision
cannot be deleted. If the target is not the default, go to step 4.

If the target is the default, tell the user it cannot be deleted until another
revision is the default. Offer to publish a corrected revision through
[update.md](update.md), which makes it the default. Do not start it without a
yes. After it succeeds, repeat step 2 and confirm that `default_revision_digest` is now
a different revision before continuing. If the user declines, stop.

## 4. Show the consequences

Tell the user, before asking for anything:

- The craft's name and CraftUri, and the store it is in.
- Who can read that store, if you know it. Do not guess.
- It cannot be undone.
- On GitHub, deletion rewrites the default branch. Copies can remain in forks,
  clones, or caches. Tell the user to rotate any exposed credential.
- It needs admin access to the store. The command refuses without it.

For a craft, also say:

- Every revision is removed, including the default one.
- The store keeps a tombstone that reserves the craft ID and releases the name.

For a revision, also say:

- Only that revision's files are removed, named `<CraftUri>@<revision>`. The
  craft and its other revisions stay.
- The index keeps a record of the revision marked deleted, so its digest stays
  reserved. The same bytes can never be published again.
- Fetching that revision fails with `Deleted` afterwards.
- A revocation on it is dropped, because a deleted revision cannot be revoked.

## 5. Choose the reason

Suggest a short reason and let the user change it. The reason is stored and
readers may see it. It must never restate the deleted content, a secret or a
person's details.

## 6. Confirm by typing

Ask the user to type the following to confirm, and nothing else:

- For a craft: the craft's name.
- For a revision: the craft's name, a space, and the first 8 characters of the
  revision digest, without the `sha256:` prefix.

Compare it exactly with what the review showed. If the answer differs or does not
come, stop. Do not ask again with a hint, and do not pass `--yes`.

## 7. Delete

Run it only after the typed answer matches:

```bash
csp craft delete '<CraftUri>' --expected-index-digest '<index_digest>' --reason '<reason>' --yes --output json
csp craft revisions delete '<CraftUri>@<revision>' --expected-index-digest '<index_digest>' --reason '<reason>' --yes --output json
```

The first deletes a craft and the second one revision. `--yes` is for this step
only. Never add it to a command before step 6.

## 8. Report

Report the returned index. For a revision deletion, also report the index digest.

The CLI also discards this machine's cached copy.

## If it fails

- A conflict means the index changed after review. Return to step 2 and
  review the new state with the user before trying again. A new confirmation is
  needed.
- `default_revision_deletion` means the target is still the default. Return to
  step 3.
- `MutationOutcomeUnknown`: do not retry. Repeat step 2 and report what you
  found. For a craft, the error `Deleted` means the deletion landed. For a
  revision, the new state shows that revision marked `deleted`.
- For a permission refusal, report the backend reason when available and stop.
- Any other failure: report it and stop.
