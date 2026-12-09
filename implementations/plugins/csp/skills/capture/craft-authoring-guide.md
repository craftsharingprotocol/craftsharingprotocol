# Craft Authoring Guide

## Metadata
- Name: `<scoped-context>__<specific-behavior>` — groups related crafts, disambiguates same-named behaviors across contexts.
- Each segment is lowercase letters, digits and hyphens, starting with a letter. Join words with `-`, never `_`. The only underscores allowed are the two in the `__` separator, e.g. `uv__system-site-packages-shadows-inherited`.
- Name must stay at or under 64 chars for full Agent Skills compatibility; CSP itself only hard-stops at 128, the slack existing for the `<scoped-context>__` prefix. Count before writing and shorten an overlong name.
- The `<scoped-context>__` prefix is optional if there's only one plausible mechanism this behavior could refer to — then `<specific-behavior>` alone is fine.
- <scoped-context> should scope the mechanism narrowly (specific tool/config/API), but generalize the trigger condition within it — not just the one instance observed.
- Description adds *new* info beyond the name (don't restate it), stated as direct cause→effect ("X breaks Y when Z"), as dense as possible — every clause competes in the index.

## Rules
- One idea per craft; self-contained (no session dependency); grounded in a real failure/surprise, not speculative.
- Don't call documented behavior a "bug"/"contradiction" without re-checking the docs — if it's covered once you scope correctly, state the boundary, not a false discrepancy.

## Body

See [craft-authoring-body.md](craft-authoring-body.md).
