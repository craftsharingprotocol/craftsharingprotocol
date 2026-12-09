# Batch capture

Extract candidate crafts from saved sessions, rank them, and create them in the
draft store. Resolve the environment and draft store first, as
[SKILL.md](SKILL.md#environment) describes.

## 1. Select sessions

- Specific session ID or substring: `csp sessions show <session-id> --output json`.
- Topic: `csp sessions search --unprocessed '<pattern>' --output json`.
  Escape regex metacharacters for literal keywords. Show excerpts and confirm
  sessions. Narrow the pattern or increase `--limit` when truncated. Ask before
  searching processed sessions.
- No topic: `csp sessions list --unprocessed --has-hints --output json`.
  Read hints with `csp sessions show <session-id> --hints --output json`.
- No hints or a full sweep: `csp sessions list --unprocessed --limit 20 --output json`.

Show sessions ordered by last activity and ask which to review. Use full returned
IDs. Read every selected session with `sessions show` and retain its `revision`.
Never reconstruct transcript paths. Selecting no sessions leaves them pending
unless the user explicitly decides that their candidates are fully reviewed.

## 2. Extract and rank

For each selected session, apply the extraction procedure as
[SKILL.md](SKILL.md#extraction) describes, with `session_id` and `revision`.
It returns the reviewed session revision,
candidate scores and rationale, and dropped items.
Retain the revision it actually reviewed. A result with `error` or `blocked`
entries, a stale revision, or a failed extraction leaves that session pending.
Each `existing` entry is a candidate already created in the draft store, for
example by an earlier run. It needs no further action. Report it with its `uri`.
If a completed extraction yields no new candidates, report the dropped reasons
and any `existing` drafts, then continue to session completion without a
creation prompt.

Keep candidates in memory with their originating session and authored folder.
For multiple candidates, read [the forge-usefulness rubric](../../rankers/forge-usefulness.md),
apply it and sort descending. Stop if it cannot be read. One candidate needs no ranking.

## 3. Create

Create every new candidate, best score first. No approval is asked: the draft stays
local, is not audited and is not published. You decide afterwards whether to keep it.

Before each create, read the candidate's `CRAFT.md` for the [description](SKILL.md#keep-share-or-discard).

```bash
csp craft create <candidates_dir>/<name>/ --output json
```

It removes the candidate folder once the craft exists. Retain `craft_uri` and
`revision` from creation.

If creation fails with a retryable error, follow
[uncertain creation](SKILL.md#uncertain-creation). Until creation is confirmed,
the session and its candidate folder stay pending. Report other
creation failures and leave the candidate pending.

## 4. Report

Show the sessions reviewed and each created draft with its CraftUri, kinds,
description, score and rationale. List `existing` drafts separately: they were
already created. Saving a draft does not publish it to another store.

## 5. Complete session review

After every candidate from a session has been created or already existed as a
draft, mark only the exact reviewed content:

```bash
csp sessions mark-processed <session-id> --revision '<revision>' --output plain
```

This includes a completed review that yields no candidates. Do not mark after
creating only some candidates or while extraction or creation failures remain
unresolved. If the revision is stale, read and review the new content before
marking. Leave the session pending if that review cannot be completed.

When every session is done and no creation is unresolved, finish the run with
`csp craft candidates finish <run> --output json`.

## 6. Keep, share or discard

Follow [keep, share or discard](SKILL.md#keep-share-or-discard) for the drafts created in this
run. Completed session review does not depend on the answer, and a discarded draft does not make
its session pending again.
