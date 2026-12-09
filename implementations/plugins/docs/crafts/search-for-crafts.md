---
title: Search for crafts
sidebar_position: 4
---
# Search for crafts

Use `/csp:discover` to look for an existing craft in your configured sources. If you need to add a source, see [Connect to a store](../connect-to-a-store.md#add-a-source).

## Describe what you need

Give the agent a symptom, goal, or question. Include a concrete detail that can help it recognize a useful result.

```user title="AI agent"
/csp:discover Find guidance for duplicate requests when the first request succeeds but the caller times out.
```

To search a single store once, name its StoreUri in your request. That search uses the named store in place of your configured sources.

## Choose a result

The agent should show matching crafts and why they fit.

```agent title="Sample response"
⏺ I found prevent-duplicate-retries in crafts. It covers retries when the first request already succeeded. Would you like me to load it?
```

Choose a result to load. CSP verifies and audits that revision before the agent reads its contents. If you already have a CraftUri, give it to the agent and ask it to use that craft.

If the search completes with no matches, try a more distinctive term or ask to search craft contents. If an audit blocks the craft, choose another result or give the craft owner the finding and the blocked revision. For store errors and other load failures, see [Troubleshoot a missing craft](../../../clients/cli/docs/workspace/diagnose-missing-craft.md).
