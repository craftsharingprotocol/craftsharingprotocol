---
name: share-store
description: Scores publishing destinations for a craft using scope and publishing policy from csp_store.json
phase: share
---

## Scoring Rules

Read the craft's content and metadata alongside each configured destination's resolved `csp_store.json`. Use semantic matching with high-confidence topic equivalences.

- +3: The craft directly fits the audience and scope in the store's description.
- +2: The craft's topics match the store's tags.
- +1: The craft provides the evidence and level of detail requested by the store's guidelines.

Explain clear policy mismatches and missing evidence. Guidelines are advisory text: do not treat them as permission to publish or as structured fields. A resolution failure is unknown fit, not a zero score.

## Recommendation

Recommend the highest-scoring store with a concrete reason based on the craft and store metadata. Publication history breaks ties only when the store still fits; the default destination breaks remaining ties. Neither history nor a default demonstrates fit. When no fit is demonstrated, ask the user to choose. Explain substantive mismatches and uncertainty beside the affected store. The sharing workflow resolves ambiguous selections and obtains approval for the prepared content and complete destination list.
