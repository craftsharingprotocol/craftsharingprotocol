---
title: Share a craft
sidebar_position: 3
---
# Share a craft

Use `/csp:share` to publish a draft or copy a published craft to another store. Start with its CraftUri and a publishing destination you can write to. If you need a destination, see [Connect to a store](../connect-to-a-store.md#add-a-publishing-destination).

```user title="AI agent"
/csp:share <CraftUri> crafts
```

Replace `<CraftUri>` with the craft's address and `crafts` with your destination alias or StoreUri.

## Check who can read the destination

Confirm who can read the actual store before sharing. Stores with the same
[audience label](../../../../specification/spec/data-model.md#audience) can have
different readers. To share with a wider audience, review selected crafts for
those readers and publish them to a separate store. Widening access to the
original store can expose earlier revisions.

## Review the prepared craft

CSP cleans a working copy for the selected store's readers. Cleaning can remove or generalize details, such as a local file path that readers need to supply for themselves. Answer any questions about what should be shared. CSP then runs the workspace's auditors on the prepared copy. If an audit blocks it, review the finding and revise the content before trying again. See [Set up your auditor](../../../clients/cli/docs/workspace/set-up-your-auditor.md).

Check the destination, the full prepared `CRAFT.md` and supporting text files, any other file details, and the audit findings. Approve publication once they look right. Approval applies to that exact prepared copy and the listed destinations. If you change the content or destinations, review and approve the newly prepared copy.

The agent might ask for approval after showing the prepared files.

```agent title="Sample response"
⏺ I replaced the local endpoint with an example URL. The audit passed for the prepared revision. Publish it to crafts?
```

## Use the published result

Once the store accepts publication, the agent reports the published CraftUri and revision digest. Give readers the CraftUri to request that craft directly. They can also [search for it](search-for-crafts.md) if they have access and have added the store as a source.

For a worked example from capture to publication, see [Share what you learned](share-what-you-learned.md).
