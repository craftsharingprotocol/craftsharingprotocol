---
sidebar_position: 10
---
# preferences.yml

## Purpose

Holds a craft's local preference values and their user confirmations. These are the local counterpart to the `preferences:` keys declared in [Data model: Preferences](../../../../../specification/spec/data-model.md#preferences). Local only: never published, never shared. `csp craft show` displays the saved values beside their declarations. Save values the user confirms with `csp craft preferences set`:

```sh title="Terminal"
csp craft preferences set '<store_uri>#<craft_id>' deployment_region=us-east-1
```

Lives outside the craft's directory at `<vault_root>/data/craft-state/<craft_id>/<store_hash>/preferences.yml`, where `<store_hash>` is the SHA-256 of the canonical store URI in UTF-8. Values are never part of a published revision. CSP reuses a confirmation across revisions when its acquisition text still matches the declaration.

## Format

```yaml
# <vault_root>/data/craft-state/<craft_id>/<store_hash>/preferences.yml
deployment_region:
  value: us-east-1
  acquire: Ask the user for the deployment region.
use_proxy:
  value: false
```

- Keys match declarations in `CRAFT.md`. Values can include `0` or `false`. A YAML null or a blank value is treated as unresolved.
- Values are never secrets. A value is substituted into content the agent reads, so API keys, tokens and passwords belong in the host's own credential mechanism.
- The `acquire` field holds the exact text approved by the user. Suggestions from cleaning and saved scalar values without acquisition text require confirmation before use.
- A confirmed key remains available to pinned revisions after a newer revision removes its declaration.
- An authoring folder's companion `preferences.yml` uses plain `key: value` entries.

## Rules

- `craft preferences set` verifies and audits the selected revision before saving any values. It rejects undeclared keys, blank values, and requests for credentials.
- `craft show` substitutes confirmed values when every referenced key resolves. Its preview displays the original text for review.
- `csp craft clean <CraftUri> --store <StoreUri>` keeps suggestions locally after a successful clean. The user confirms them before use.
