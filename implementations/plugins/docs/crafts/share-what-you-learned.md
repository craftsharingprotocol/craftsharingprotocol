---
title: Share what you learned
sidebar_position: 3
---
# Share what you learned

Capture a lesson when you can explain what happened, when it applies, and how you verified it. This example starts in an agent session with the CSP plugin set up.

## Capture a lesson from the session

Suppose a request timed out after the server had already handled it, and the retry duplicated the operation. After fixing it, ask the agent to save the lesson.

```user title="AI agent"
/csp:capture Save how we fixed duplicate requests after a timeout. Include the reproduction and the regression test that verified the fix.
```

CSP saves a draft locally. Review the draft and make sure it says when the fix applies. Copy the draft's CraftUri for the next step.

## Capture from a file or include a supporting asset

Try the same retry lesson with an existing checklist. This is another form of [inline capture](capture-a-craft.md#capture-from-this-session-or-a-file).

```user title="AI agent"
/csp:capture Use docs/retry-checklist.md to capture how we verify retry behavior.
```

If readers need a small, stable file to apply the craft, say which file should travel with the draft.

```user title="AI agent"
/csp:capture Save what we learned about duplicate requests and include docs/retry-flow.svg as a supporting asset.
```

Review the draft guide and its supporting files. See [when to link or bundle a supporting file](capture-a-craft.md#link-or-bundle-a-supporting-file).

For the bundled example, look for `assets/retry-flow.svg` in the draft's supporting files and a link to it in `CRAFT.md`.

## Pick the publishing destination

Pick a configured publishing destination you can write to. This example uses the alias `crafts`. If your destination needs setup, see [Add a publishing destination](../connect-to-a-store.md#add-a-publishing-destination).

## Review and publish

In the same session, run the following with the CraftUri from capture and the destination alias you picked.

```user title="AI agent"
/csp:share <CraftUri> crafts
```

Check that the prepared craft keeps the retry guidance and verification step. Follow the [review and approval steps](share-a-craft.md#review-the-prepared-craft) before publishing.

For example, the review summary might say that the copy uses a generic endpoint in place of an internal URL, the audit passed, and only selected readers can access `crafts`.

After publication, look for a confirmation like this. The example shortens the revision digest.

```agent title="Sample response"
⏺ Published prevent-duplicate-retries to crafts. CraftUri csp+https://github.com/alice/crafts#craft_4z3gq4mysx9j79mr9dby5grfgq, revision sha256:89abcdef….
```

A reader with access and that store configured as a source can run `/csp:discover duplicate retries after a timeout` or ask their agent to use the published CraftUri.
