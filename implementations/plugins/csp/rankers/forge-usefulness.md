---
name: forge-usefulness
description: Scores proposed crafts from Forge extraction by actionability and reuse potential
phase: forge
---

## Scoring Rules

Use semantic judgment throughout.

- +5: type is `failure` (rare, high-signal, directly governs future behavior)
- +4: type is `pattern` (most broadly reusable)
- +3: type is `technique` (actionable, concrete)
- +2: type is `workflow` or `insight`
- +1: type is `architecture`
- +1: craft name does not conflict with an existing draft in the draft store (novel addition)

## Filter Threshold

Minimum score to include: 2

## Labels

| Score | Label |
| --- | --- |
| 5–6 | ●●● high |
| 3–4 | ●● med |
| 1–2 | ● low |
