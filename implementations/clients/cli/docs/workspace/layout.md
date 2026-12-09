---
title: Workspace layout
---
# Workspace layout

CSP uses `~/.csp/` by default. These are the main paths you can expect to see as you set up and use a workspace. Run [`csp status`](../commands/status.md) to see the workspace, draft store, and store connections in use.

```text
~/.csp/
├── .cache/
├── .workspace-version
├── logs/
└── vault/
    ├── config/
    │   ├── auditors.yml
    │   ├── config.yml
    │   ├── servers.yml
    │   └── stores.yml
    └── data/
        ├── analytics/
        ├── craft-state/
        └── drafts/
            └── store/
                └── .csp_store/
```

- **`vault/config/`** holds [settings](config.yml.md), the [auditor registry](auditors.yml.md), [backend registrations](servers.yml.md), and [search sources and publishing destinations](stores.yml.md). CSP creates `servers.yml` when you register a backend.
- **`vault/data/`** holds the default draft store at `drafts/store/`, local [analytics events](analytics.md), and craft-specific state such as [audit records](audit-records.md). CSP creates `craft-state/` when it saves that state.
- **`.cache/` and `logs/`** hold cached data and diagnostic logs. **`.workspace-version`** records the workspace format version.
