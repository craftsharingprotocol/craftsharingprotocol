---
name: search-store
description: Scores store search results against the current task and craft library using csp_store.json
phase: search
---

## Scoring Rules

Use semantic matching with high-confidence topic equivalences. Inputs are the current task or conversation, store-scoped craft search results, and each candidate's resolved `csp_store.json` metadata.

- +3: The store's description and tags directly address the current task.
- +2: The store covers a concrete topic gap identified in the local craft library.
- +1: The store's tags complement topics already represented in the library.

Use `guidelines` to explain the store's intended scope and evidence expectations. Do not invent personal needs, offers, or projects. Without task context, use library fit; without either, present metadata without a relevance claim.

## Ordering

Sort by score descending and preserve backend order for ties. Explain each match with the specific task or library topic and the supporting metadata. Show zero-score stores as having no demonstrated match. Show stores with unavailable metadata separately, with the resolution error. Do not silently discard either group.
