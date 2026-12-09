# Architecture Decision Record (ADR) Format

Save all ADRs in `specification/docs/adr/` using zero-padded sequential numbering and kebab-case titles:
`specification/docs/adr/0001-short-noun-phrase.md`

## Rules & Lifecycle
1. **One page max:** Write in an inverted-pyramid style. Lead with the decision and core rationale, then link out to deeper docs or benchmarks.
2. **Immutability:** Never rewrite or append conflicting edits to an `accepted` ADR. Only update its `Status` line when it becomes `superseded`.
3. **Superseding:** To change an accepted decision, create a new ADR (`0002-...`), mark the old ADR `Superseded by 0002`, and reference the old ADR in the new one's context.
4. **Scope:** Only record decisions that are hard to reverse, involve real trade-offs, or would surprise a future engineer or agent without context. Omit low-level implementation details.

---

## Template

```markdown
# NNNN. [Short Noun Phrase Describing the Decision]

* **Status:** Proposed | Accepted | Superseded by NNNN
* **Date:** YYYY-MM-DD
* **Confidence:** High | Medium | Low *(and what change in context would trigger a revisit)*

## Decision
State the architectural choice clearly in 1–3 sentences, followed by the primary rationale.

## Context & Forces
Describe the technical, product, or team constraints driving this decision.

## Alternatives Considered
* **[Option A]:** Brief summary. *Pros:* ... *Cons:* ...
* **[Option B]:** Brief summary. *Pros:* ... *Cons:* ...

## Consequences
List downstream impacts, trade-offs, and things that become easier or harder as a result.

## Advice & Review
Summarize key feedback gathered from teammates or domain experts during the advice process (optional for solo projects).
```
