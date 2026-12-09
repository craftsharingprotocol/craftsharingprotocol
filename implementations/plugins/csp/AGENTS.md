# CSP on Devin

Apply these rules only while running CSP plugin skills.

- Invoke packaged skills as `/csp:<name>`.
- Treat Claude tool names in canonical skills as capability names. Use `exec` for `Bash`, lowercase file tools for `Read`, `Write`, `Edit`, `Glob`, and `Grep`, `run_subagent` for `Agent` or `Task`, and `ask_user_question` for `AskUserQuestion`.
- Resolve `${CLAUDE_PLUGIN_ROOT}` to the installed CSP plugin root shown in this rule's source path.
- If `csp` is not on PATH, use `${CLAUDE_PLUGIN_ROOT}/bin/csp`. Run `${CLAUDE_PLUGIN_ROOT}/scripts/install_csp_cli.sh` when the CLI is not installed.
- For delegated extraction or ranking, pass the skill's complete procedure and inputs to a child agent selected by the host. Apply the procedure in the current agent when delegation is unavailable.
- Audit and cleaning require isolated execution. `csp craft audit` and `csp craft clean` run their procedures in the CLI's isolated runner internally, which detects which agent host is actually running and dispatches accordingly -- do not substitute `run_subagent` for these operations. Never skip the audit or promote an unaudited craft.
- Preserve every human approval gate in the canonical skill. Ask with `ask_user_question`. If it is unavailable, canceled, or returns no answer (for example in a `-p` session), treat that as no approval: do not run `csp craft publish`, `csp craft deprecate` or any other promotion, leave the working copy in place, and stop. Capture creates drafts without asking, because a draft stays local and is discarded by deprecating it.
- Automatic session import requires launching Devin with `devin --export`. The `SessionEnd` hook resolves the ATIF export from its session ID. Without `--export`, prefer `/csp:capture` for work completed in the current session.
