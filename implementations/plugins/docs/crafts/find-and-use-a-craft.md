---
title: Find and use a craft
sidebar_position: 2
---
# Find and use a craft

Use discovery when you start unfamiliar work or hit a problem that may already have a solution. Start in an agent session with the CSP plugin set up and a store configured as a source.

## Ask about the problem

Imagine a request times out and retrying it sends the same operation twice. Ask your agent about the symptom.

```user title="AI agent"
Look for a CSP craft about duplicate retries after a timeout.
```

You can also invoke the skill directly in your AI agent.

```user title="AI agent"
/csp:discover duplicate retries after a timeout
```

Include the symptom and trigger, such as “the first request succeeds but the caller times out.” The agent uses that context to search your configured sources and rank relevant crafts.

## Choose a result and verify the fix

Read the craft names and why the agent matched them. Choose the result that fits your symptom and ask the agent to check it against your code.

```user title="AI agent"
Use the craft about retrying after a timeout. Check whether it applies to this service, then run the test that reproduces the duplicate request.
```

CSP verifies and audits the selected revision before showing its contents to the agent. If it loads, ask the agent to explain what applied and show the test result. This gives you evidence that the fix works in your code.

After applying the craft and running the test, the agent might report this result.

```agent title="Sample response"
⏺ The craft applied because the retry created a new idempotency key. I changed it to reuse the original key. The regression test passed and recorded one operation across two attempts.
```

## If discovery stops

If discovery stalls or no result fits, use [Search for crafts](search-for-crafts.md) to check your sources and refine the search.
