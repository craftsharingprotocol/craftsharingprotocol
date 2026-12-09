---
name: issue
description: File a bug or feature request on the CSP GitHub tracker. Triggers on "open issue", "file issue", "report bug", "csp issue".
allowed-tools: Bash(gh issue list *), Bash(gh issue comment *), Bash(bash */scripts/open_issue.sh *), Bash(csp * config get*), AskUserQuestion, exec
---

# CSP: Open Issue

`gh` and the issue scripts reach the tracker, so a sandbox can block them. Follow [the shared sandbox procedure](../../instructions/sandbox.md). When filing is blocked, give the user the title, the body and the command to run.

## Tracker

Issues go to `github.com/craftsharingprotocol/craftsharingprotocol`. Use `github.com/craftsharingprotocol/craftsharingprotocol` as `--repo` in every `gh issue` command below.

## Step 1 - Search for related issues (always)

Before filing, search for open issues that may be related:

```bash
gh issue list --repo github.com/craftsharingprotocol/craftsharingprotocol --state open --search "<keywords>" --limit 5 --json number,title,url
```

Use 2-3 keywords from the title. Parse the JSON output.

## Step 2 - Decide

- If no results: proceed to Step 3.
- If results found: present them as a numbered list showing number, title, and URL. Then use `AskUserQuestion` to ask the user:
  - (a) Add a comment to one of the existing issues
  - (b) Create a new issue anyway
  - (c) Cancel

Branch on the user's response:
- **Comment**: proceed to Step 3a.
- **Create**: proceed to Step 3b.
- **Cancel**: confirm cancellation and stop.

## Step 3a - Comment on existing issue

```bash
gh issue comment <number> --repo github.com/craftsharingprotocol/craftsharingprotocol --body-file - <<'CSP_ISSUE_BODY'
<body>
CSP_ISSUE_BODY
```

Show the user the issue URL and note it was a comment on an existing issue.

## Step 3b - File new issue

```bash
bash ${CLAUDE_PLUGIN_ROOT}/scripts/open_issue.sh --label <bug|enhancement> --body-file - '<title>' <<'CSP_ISSUE_BODY'
<body>
CSP_ISSUE_BODY
```

Show the user the returned URL.

Pass the body through the quoted heredoc, never as a double-quoted argument: the shell would run backticks and expand `$` in Markdown. Keep the title in single quotes and free of single quotes. If the body contains the delimiter line, pick another delimiter.

**Identity** - `gh` files the issue as the user's current GitHub login for the tracker host, and `open_issue.sh` records that login in the body. If `gh` has no login for that host, do not try to log in. Give the user the title, the body and the command to run.

**Bug** - Offer it by [the shared failure step](../../instructions/report-failure.md), then file it once the user says yes. Do not file without a yes. Body: what the user tried, exact error, steps to reproduce, expected vs actual.

**Enhancement** - file when the user asks for a capability CSP does not have.
