# 0002. API design principles

* **Status:** Proposed
* **Date:** 2026-11-28
* **Confidence:** High. Revisit when a simpler shape makes a representative workflow harder to write correctly.

## Decision

Design the wire contract around what callers need to do and what each field promises. Reuse names and types for the same concepts. Give each field a scope that explains its meaning when a caller encounters it in a payload, type, or example.

## Context & Forces

Uniform syntax makes APIs easier to learn. Callers also need to distinguish a resource from a search hit, an observed version from a current selection, and an input from a committed record. The design has to satisfy both needs.

## Principles

1. **Start with the caller's next action.** Write out a realistic read, write, and failure path before choosing the shape. Count follow-up calls and transformations, and check whether another actor can change the answer between reads. Return related facts together when the caller needs to act on them together.
2. **Let field ownership determine placement.** A cursor belongs to its page, and relevance belongs to its hit. A wrapper earns its place when it names an otherwise ambiguous value, groups facts about one thing, or gives adjacent fields distinct owners. A named collection already provides context for its members.
3. **Give independently changing facts separate names.** An immutable version identifier and a mutable default pointer are distinct because either can differ from the other. When two fields would always carry the same fact, use one. Make each address explicit about whether it identifies a resource over time or an exact version.
4. **Shape requests around intent and results around committed facts.** Make the target and preconditions easy to find. Group inputs that form one submission. Keep short command arguments together at the call site. The server owns recorded actors, timestamps, and resulting state.
5. **Make partial responses honest about what they contain.** A projection can omit fields while preserving the types and meanings of those it shares. Put derived facts at the level that owns the derivation. Add detail to a high-volume response when a caller needs it, and account for the reads and consistency guarantees required to produce it.

## Alternatives Considered

Universal response templates make generic tooling simpler when every result has the same roles. Storage-shaped APIs reduce translation when clients truly need entire stored records. Use those designs when those benefits apply to the actual call sites. Production APIs offer precedents to test against the workflow and invariants at hand.

## Consequences

Review a proposed shape with a representative request and response, including a case where two similar-looking facts diverge. Turn the guarantees callers rely on into contract tests. Once released, account for client reliance when changing a field's path, type, or meaning.
