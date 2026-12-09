# 0001. GitHub deletion and history

* **Status:** Proposed
* **Date:** 2026-11-28
* **Confidence:** High. Revisit if CSP controls retention for revision payloads outside Git.

## Decision

Have `crafts/delete` and `crafts/revisions/delete` publish the deletion and
rewrite the default branch in one conditional update. Prepare both changes
in a disposable Git repository. If preflight blocks the rewrite, preserve
the live Craft.

## Context & Forces

A deletion commit removes revision files from the current tree. Older commits
can still serve those bytes to repository readers. GitHub can retain copies by
old commit ID, and other refs, forks, and clones can retain their own copies.
[GitHub sensitive data removal](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)

## Alternatives Considered

* **Commit deletion and then run a separate purge.** Operators can choose when
  to coordinate the rewrite. Failure between the two writes would leave the
  Craft deleted in CSP while the published branch still serves its history.
* **Move revision payloads outside Git.** Storage with controlled retention
  could support stronger guarantees for future publications. It would change
  the storage model, and existing Git history would still require cleanup.

## Consequences

* Deletion applies to public, private, and internal repositories whose default
  branch is the sole advertised ref. A conditional force-push preserves newer
  branch writes and respects GitHub's push rules.
* The prepared tree keeps the tombstone or deleted revision record and the
  unrelated store content. The rewrite refuses to remove bytes that remain
  reachable under other paths.
* The backend keeps deleted Git blob IDs in the Craft's `deleted-blobs/`
  directory, keyed by revision digest or `craft` for the whole Craft. A retry
  checks these IDs against all objects reachable from the observed default
  branch. Whole-Craft deletion includes records from earlier revision purges.
* For a legacy deletion, reachable indexes and manifests identify the
  original payloads. Missing evidence prevents confirmation. A concurrent
  update during push acknowledgement triggers verification of a fresh snapshot.
* Operators still handle GitHub-retained objects and copies elsewhere.
