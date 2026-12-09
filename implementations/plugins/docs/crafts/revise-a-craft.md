---
title: Revise a craft
sidebar_position: 5
---
# Revise a craft

Use `/csp:revise` to edit a local draft or publish an update to a craft in its existing store. For a published craft, you need write access to that store.

```user title="AI agent"
/csp:revise <CraftUri> update
```

Give the agent the CraftUri and describe what needs to change. For example, ask it to clarify which timeout errors are safe to retry and add the test that verifies the change.

## Review the update

Check the proposed edits before approving the new revision. For a published craft, CSP prepares the edited copy for the same readers and audits it before publication. A reply might look like this.

```agent title="Sample response"
⏺ I clarified which timeouts are safe to retry and added the regression test. The audit passed. Publish this revision to crafts?
```

After approval, the agent reports the CraftUri pinned to the new revision.

If a newer craft supersedes this one, ask `/csp:revise` to deprecate the older craft with the reason and the replacement's CraftUri. Check both craft addresses before approving that change.
