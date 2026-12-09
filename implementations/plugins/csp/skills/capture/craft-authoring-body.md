# Craft Body Rules

The body loads into context on every use. Litmus test for every line: would an agent act correctly without it? If yes, cut it.

- No body beats a body — omit entirely if the description alone is actionable.
- Answer questions, don't fill sections. One sentence can answer several; skip any already answered by the name/description.
- State the mechanism once, operationally (a command, a step, a check) — never restate in prose what that already shows.
- Fold edge cases into the step they affect as a parenthetical, not their own section.
- Target 60–75% shorter than a naive first draft.

**Standard crafts** (pattern/technique/insight/workflow/architecture) answer:
- What problem does this solve, and what's the fix?
- How is it applied — commands, steps, code?
- How to test it or reproduce the result, if verifiable?
- When does it apply, and when would applying it be wrong?

**Failure crafts** answer:
- what happened, root cause, detection signal, governance implication, corrective craft (if any), how to reproduce (if not already implied by detection signal)
