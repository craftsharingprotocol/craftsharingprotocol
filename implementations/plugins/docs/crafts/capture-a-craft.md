---
title: Capture a craft
sidebar_position: 2
---
# <img src="../../../../docs/logos/concepts/csp-craft-mark.svg" width="32" height="32" alt="" /> Capture a craft

Use `/csp:capture` in your agent session to save a reusable lesson as a local draft. Say when the lesson applies, what worked, and how you verified it.

## Capture from this session or a file

Give the agent something specific to capture. Both prompts below use inline capture, which creates one draft from a conversation or artifact.

```user title="AI agent"
/csp:capture Save how we prevented duplicate retries after a timeout. Include the regression test that verified it.
```

```user title="AI agent"
/csp:capture Turn docs/retry-checklist.md into a craft for verifying retry behavior.
```

To look for lessons in earlier sessions, give a time range or topic. Batch capture can produce several drafts.

```user title="AI agent"
/csp:capture Review last week's sessions for lessons about retry behavior.
```

## Link or bundle a supporting file

The capture mode describes where the lesson comes from. The draft's guide, `CRAFT.md`, can also point readers to a supporting file they need to use it.

- **Link to the maintained file** if the intended readers can access it and should use the latest copy. Ask the agent to link to the retry checklist in its source repository.
- **Bundle a copy** if the craft depends on a small, stable file that readers would have trouble recreating. For example, ask the agent to include `docs/retry-flow.svg` as a supporting asset. The draft carries the file under `assets/`, and `CRAFT.md` links to it by relative path.

Check that the guide still explains the lesson on its own. Review any bundled files before sharing the craft.

## Review the draft

The agent should show the craft's name, CraftUri, what it covers, and its supporting files. A reply might look like this.

```agent title="Sample response"
⏺ I saved prevent-duplicate-retries as a draft. It explains when to reuse the original idempotency key and includes the regression test. Keep it as a draft, keep and share it, or discard it?
```

Keep the CraftUri if you want to [share the draft](share-a-craft.md) later.
