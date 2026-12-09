# Inline capture

One artifact in, one craft created in the draft store. Resolve the environment,
draft store and `candidates_dir` first, as [SKILL.md](SKILL.md#environment)
describes. Nothing here audits, ranks or publishes the draft, and no approval is
asked before it is created. You decide afterwards whether to keep it.

## 1. Gather

Capture only a concrete artifact (file path, "this script", pasted content) or a conversation pattern ("save this as a craft"). Read or synthesize it into self-contained input before extraction. For a bare topic or keyword, ask for the artifact, or switch to [batch capture](batch.md) to search sessions.

## 2. Extract

Apply the extraction procedure's inline mode as
[SKILL.md](SKILL.md#extraction) describes, with
`source_content: <the artifact or description>`. It returns:

```json
{"crafts": [{"name": "<name>", "type": "<type>", "kinds": ["..."], "description": "<one line>", "scores": {"...": 0}, "below_bar": ["..."], "rationale": "<why>"}], "dropped": []}
```

Four other results stop the run, and none creates anything:

- `duplicate_of`: the draft store already has this craft. Report its CraftUri and stop.
- `blocked`: the candidate folder already exists. Report its path and stop.
- `error`: the duplicate check could not complete. Report it and stop.
- Empty `crafts`: report that nothing was captured and stop.

## 3. Create

Before each create, read the candidate's `CRAFT.md` for the [description](SKILL.md#keep-share-or-discard).

```bash
csp craft create <candidates_dir>/<name>/ --output json
```

It assigns the id, creator and creation time, writes the craft to the draft store, removes the candidate folder, and returns `craft_uri`. Exit 1 reports the problem as JSON `error`, or as an `ERROR:` line for local problems:

- A message naming a metadata field: fix that field in `CRAFT.md` and retry once.
- A retryable error: follow [uncertain creation](SKILL.md#uncertain-creation) and report the result.
- Anything else, or a retry that still fails: surface the message and stop. The candidate folder stays in place.

## 4. Keep, share or discard

Give the user the `craft_uri`, then follow [keep, share or discard](SKILL.md#keep-share-or-discard) for this one draft.

## 5. Report

Say what was done and what is not. If `below_bar` lists virtues, name them in a short heads-up: quality never refuses a create, only the duplicate check does. Then say what is not done:

- Unless the user chose to share it, it is a draft in the local draft store. To publish it later, run `/csp:share <craftUri>`.
- Preference values are not recorded here. A craft that declares preferences asks for them when used. Clean may save values locally at share time.
- This session is not marked as mined, so batch capture may review it again. Its duplicate check finds this draft and drops the candidate.

Then finish the run: `csp craft candidates finish <run> --output json`.
