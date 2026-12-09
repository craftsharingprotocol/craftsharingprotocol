# Report a Failure (Shared Step)

When CSP fails unexpectedly and gets in the user's way, offer to file an issue so they are never stuck and the team hears about it.

## When to offer

Offer when both of these hold:

- A CSP command or script failed with a traceback, a script error, or a non-zero exit that no documented step explains.
- It got in the user's way. It blocked the task, or it forced a workaround, extra steps or a different approach, even if the workaround worked.

## When not to offer

- Expected failures: GitHub login needed, a sandbox block, "already initialized", bad input, and network or offline errors. Follow their own guidance.
- A failure that a plain retry fixed, with no workaround and no lasting effect.
- A failure the user already declined to report this session.

Offer at most once per distinct failure. A "no" is final.

## How to offer

If you worked around the failure, finish the step first. Do not interrupt the task to ask.

Ask one line, for example: "This looks like a CSP bug. Want me to file an issue?"

Say that the issue is opened with the user's current GitHub login for the tracker host, when there is one. The user is named on it as the author. If there is no login, say so and give the user the title, the body and the command to run, as `/csp:issue` describes.

On yes, invoke `/csp:issue`. On no, drop it and continue.
