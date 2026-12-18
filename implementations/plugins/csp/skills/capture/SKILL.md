---
name: capture
description: Saves work as craft drafts in the local draft store. Mines session transcripts in batch, or captures one artifact right now. Triggers on "save this as a craft", "create a craft", "craft this", "forge crafts", "extract crafts", "csp capture".
argument-hint: "[session-id... | for period <period> | <file path, pasted content, or description of what to save>]"
allowed-tools: Bash(csp craft create *), Bash(csp --output * craft create *), Bash(csp --output * craft deprecate *), Bash(csp craft candidates *), Bash(csp --output * craft candidates *), Bash(csp craft search *), Bash(csp --output * craft search *), Bash(csp --output json status), Bash(csp sessions list *), Bash(csp --output * sessions list *), Bash(csp sessions show *), Bash(csp --output * sessions show *), Bash(csp sessions search *), Bash(csp --output * sessions search *), Bash(csp sessions mark-processed *), Bash(csp --output * sessions mark-processed *), Bash(csp --output * config get), Bash(csp * config get*), Bash(csp craft deprecate * --output json), Bash(csp config get --output plain), Bash(csp status --output json), Read, Write, Edit, Agent, AskUserQuestion, exec, edit
---

# CSP Capture

Save work as craft drafts in the local draft store. Every candidate that passes
extraction is created as a draft, and you decide afterwards whether to keep it.
Drafts stay local and are not audited. To publish one, `/csp:share` cleans a copy
for the chosen store, audits that copy and publishes it. To edit one, use `/csp:revise`.

## Choose a mode

- **Inline**: a concrete artifact (file path, "this script", pasted content) or
  a conversation pattern ("save this as a craft"). Follow [inline.md](inline.md).
- **Batch**: session IDs, a period, a topic or keyword, or no argument. Follow
  [batch.md](batch.md). A bare topic is not an inline capture. Batch resolves
  it with session search.

## Environment

Run `csp config get --output plain` and retain its workspace paths for extraction.
Stop on a nonzero exit.

Resolve the draft store from the entry marked `draft: true` in
`csp status --output json`. Stop if the report is unavailable or the draft
store is missing or has an error. Status can exit 1 for unrelated health
findings. Report those and continue if the draft store is available.

Allocate the folder candidates are authored in:

```bash
csp craft candidates start --output json
```

Retain `run` and retain `path` as `candidates_dir`. It is temporary. `csp craft create`
removes a candidate folder once its craft exists in the draft store. The run
itself stays until `csp craft candidates finish` removes what is left. When the
run ends, finish it: `csp craft candidates finish <run> --output json`. Skip
that while a creation is unresolved, so its retry still has the folder.

## Extraction

Both modes apply [the extraction procedure](extract.md) with
`draft_store: <StoreUri>`, `candidates_dir` and the resolved workspace paths. When delegation is
permitted and useful, give a child agent the complete procedure, its source
path for resolving authoring references, and the inputs. Let the host choose
its profile and parallel execution. Otherwise apply it in the current agent.
It writes `<candidates_dir>/<name>/CRAFT.md` folders.

## Keep, share or discard

Creating a draft asks nothing. Once the drafts exist, ask what to do with them. Use
AskUserQuestion when it is available, and a plain question otherwise.

Describe each draft before asking. Read its `<candidates_dir>/<name>/CRAFT.md`
before `craft create` removes the folder, and retain the facts below. Give:

- CraftUri, name and kinds.
- What it is for and when it applies.
- A short summary of its steps or content.
- Its supporting files.
- Declared preference keys, without values.
- The source session, in batch mode.
- Any `below_bar` virtues.

For one draft, give that description, then offer:

- **Keep and share**: hand off to `/csp:share <craftUri>`. Share audits a cleaned copy and asks
  before anything reaches another store.
- **Keep as a draft**: leave it in the draft store.
- **Discard**: deprecate it, using `index_digest` from creation:

  ```bash
  csp craft deprecate '<craftUri>' --expected-index-digest '<index_digest>' --reason 'Discarded after capture' --output json
  ```

  Report the result. Never discard a draft the user did not choose.

For several drafts, give each description in a compact block and ask once: keep all as drafts, keep and share all, or choose
which to discard. When choosing, ask which drafts to discard and discard only those. Then offer
to share the drafts that remain.

Never publish, and never discard, without an answer. No answer leaves every draft in the draft
store.

## Uncertain creation

A retryable failure of `craft create`, such as `Unavailable`, an internal
error or a lost connection, may or may not have created the craft. Its JSON
carries `attempt` with `craft_uri` and `revision`. Search the draft store
with `csp craft search --store <draft_store> --craft-id <attempted_id> --output json`.
Take the ID from `attempt.craft_uri`. A hit with that URI and the attempted
revision counts as created. If the outcome is still uncertain, give the user the
attempted URI and digest and leave the candidate pending. Another create
assigns a new Craft ID.

## Related Skills

On unexpected failure, follow [the shared failure step](../../instructions/report-failure.md).
