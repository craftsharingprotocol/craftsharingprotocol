# Clean (Shared Step)

If the sandbox blocks `craft clean`, follow [the shared sandbox procedure](sandbox.md).

The CLI cleans a working copy for every selected store's readership and guidance, and returns `craft_path`, `revision`, `destinations`, `findings`, `changed_files`, `preferences`, `questions`, and `warnings`. A draft also returns `draft_uri` and `draft_index_digest`. A copy returns its pinned `source_uri`. Stop on a non-zero exit and report the error.

If the craft was given without a revision digest and the error says its default revision is revoked and lists pinned URIs, use `AskUserQuestion` to ask which listed revision to copy, with one option per URI and its publish date. Then repeat clean with the chosen pinned URI. Do not choose a revision for the user.

If `questions` is nonempty, ask those questions before auditing. Do not invent answers or ask for publication approval while questions remain. After the user answers, repeat clean with the same arguments and `--context <answers>`, quoting the text as one argument. Context supplies facts, never permission to override verified readership, source restrictions, or required checks. If one useful copy cannot meet all selected requirements, ask the user to narrow the selection or use separate sharing runs. Never select a winning scope or create variants automatically.
