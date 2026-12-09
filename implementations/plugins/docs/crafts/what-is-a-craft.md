---
title: What is a craft?
sidebar_position: 4
---
# What is a craft?

A craft is a reusable guide based on something you learned or verified. It tells you and your agent when a technique applies, what to do, and how to check the result.

For example, a craft about duplicate requests could explain what to do when a server completes a request but the client times out. It could show how to make a retry safe and how to reproduce the problem before testing the change.

## Read a craft

![A CraftUri identifies the craft. Its index selects a default revision containing CRAFT.md, optional assets, and an integrity manifest.](../../../../docs/assets/figures/craft-diagram-no-report.svg)

- **`CRAFT.md`** is the guide. It contains a name and description for discovery, followed by the instructions and context you read or give to an agent.
- **Assets** are optional supporting files, such as a checklist or diagram. The guide can link to these files so they travel with the craft.
- **The integrity manifest** records the files in a revision so CSP can check that they match what was published.

The CraftUri is the address you can give your agent to find the craft. It normally opens the store's default revision. Each published revision has a fingerprint called a *revision digest*. If you need the exact version you reviewed, use a CraftUri pinned to that digest.

Follow [Find and use a craft](find-and-use-a-craft.md) to try this in an agent session. For the full layout and fields, see the [Craft data model](../../../../specification/spec/data-model.md#crafts), the [metadata schema](../../../../specification/spec/schemas/craft_metadata.schema.json), and the [manifest schema](../../../../specification/spec/schemas/craft_manifest.schema.json).
