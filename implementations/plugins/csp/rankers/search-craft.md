---
name: search-craft
description: Ranks craft discovery candidates against the user's task and working context
phase: search
---

Rank all supplied candidates together across stores and query variants. Use
semantic relevance, descriptions and matching excerpts. Prefer direct evidence
that a craft addresses the current problem over keyword overlap alone. Without
working context, judge relevance to the query without inventing personal needs.

Score relevance from 0.0 to 1.0 and explain the fit with the supplied evidence.
By default, omit scores below 0.3. Preserve input order for equal scores.
Select the best ten only after comparing the complete candidate set.
