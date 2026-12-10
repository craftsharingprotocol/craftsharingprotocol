# CSP Inspector

A local web interface for a CSP Backend RPC 0.1 stdio process. It keeps one
backend running, binds to `127.0.0.1`, and does not modify the CSP workspace.

![CSP Inspector sending a crafts/search request and showing the JSON-RPC response.](../../docs/assets/csp-inspector.webp)

## Start

From the repository root, run Inspector with the bundled read-only example
backend and craft.

```sh title="Terminal"
uv run --project tools/inspector --locked csp-inspector \
  --uri-prefix csp+demo:// \
  --example-craft 'csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq' -- \
  "$(pwd)/sdk/tests/fixtures/read_only_backend.py"
```

Open the printed URL, select `crafts/fetch`, and click **Send**. Quit with
Ctrl-C to close Inspector and the backend process.

Each `--uri-prefix` is a trusted location ending in `/`, and covers everything
under it. Repeat it for more locations.

Run `uv run --project tools/inspector --locked csp-inspector --help` to list
every option.

### Inspect a local file store

From the repository root, run Inspector with the [file backend](../../implementations/backends/file/README.md).
This command opens the default draft store. To open another store, set
`STORE_ROOT` to the canonical absolute path of a directory that contains it.

```sh title="Terminal"
STORE_ROOT="$HOME/.csp/vault/data/drafts"
uv run --project tools/inspector --locked csp-inspector \
  --uri-prefix "csp+file://${STORE_ROOT// /%20}/" \
  --examples implementations/backends/file/inspector_examples.json -- \
  uv run --quiet --project implementations/backends/file --locked \
  csp-backend-file serve --stdio --root "$STORE_ROOT"
```

Open the printed URL, select `stores/search`, and from the **Examples…**
dropdown choose **Find local stores**. The request lists the stores under
`--root`. Click **Send**.

To browse a result, copy its `store_uri`, select `crafts/list`, and paste it
into the request.

```json title="crafts/list request"
{
  "store_uri": "<store_uri from the stores/search result>"
}
```

Click **Send**. The response lists the crafts in that store, sorted by name.

### Inspect a GitHub store

Sign in to the host with `gh`. Then, from the repository root, run Inspector
with the [GitHub backend](../../implementations/backends/github/README.md#start-the-backend-and-connect).

```sh title="Terminal"
uv run --project tools/inspector --locked csp-inspector \
  --uri-prefix csp+https://github.com/ \
  --examples implementations/backends/github/inspector_examples.json \
  --download-origin https://raw.githubusercontent.com -- \
  uv run --quiet --project implementations/backends/github --locked \
  csp-backend-github serve --stdio --host github.com
```

Select `crafts/list`, and from the **Examples…** dropdown choose
**Browse the demo store**. The request names the GitHub
[demo store](https://github.com/craftsharingprotocol/csp-demo-store) by its URI.

```json title="crafts/list request"
{
  "store_uri": "csp+https://github.com/craftsharingprotocol/csp-demo-store"
}
```

Click **Send**. To browse another store, replace `store_uri` with one from a
`stores/search` result.

`crafts/assets/fetch` returns small files inline and larger ones as download
URLs.

[Allow file downloads](#allow-file-downloads) explains how `--download-origin`
enables URL previews.

## Customizing requests

### Add your own example requests

The **Examples…** dropdown beside **Request** lists example requests for the
selected method. To add your own, list them in a JSON file. Group them by RPC
method and give each one a label for the dropdown. Run this in the repository
root to create `my-examples.json`.

```sh title="Terminal"
cat > my-examples.json <<'EOF'
{
  "stores/resolve": {
    "Inspect the sample store": { "store_uri": "csp+demo://example/store" }
  },
  "crafts/fetch": {
    "Read the retry helper": {
      "craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq"
    }
  }
}
EOF
```

Start Inspector with `--examples`.

```sh title="Terminal"
uv run --project tools/inspector --locked csp-inspector \
  --uri-prefix csp+demo:// \
  --examples my-examples.json -- \
  "$(pwd)/sdk/tests/fixtures/read_only_backend.py"
```

Select `crafts/fetch`, and from the **Examples…** dropdown choose **Read the
retry helper**. Then click **Send**. The response contains the craft's
information.

### Fill example requests from a real craft

Start Inspector with `--example-craft` and the craft's URI.

```sh title="Terminal"
uv run --project tools/inspector --locked csp-inspector \
  --uri-prefix csp+demo:// \
  --example-craft 'csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq' -- \
  "$(pwd)/sdk/tests/fixtures/read_only_backend.py"
```

At launch, Inspector resolves the craft's store, fetches the craft, and fills
the built-in example requests with its addresses and current revision and index
digests.

Select `crafts/fetch`. The **Request** box already holds the craft's URI:

```json title="Request"
{
  "craft_uri": "csp+demo://example/store#craft_4z3gq4mysx9j79mr9dby5grfgq"
}
```

Click **Send** to fetch the craft. The response contains the craft's
information.

### Pick field values

Click the magnifying glass beside a field to pick its value from the backend.

<img src="../../docs/assets/inspector-value-picker.webp" width="515" alt="The magnifying glass beside craft_uri opens a Craft URI picker. Fetch loads the crafts in the selected store, and the list shows retry-helper." />

### Send a batch

Read methods can send a [JSON-RPC batch](../../specification/spec/protocol.md#base-protocol).
From the **Examples…** dropdown choose **Batch request** to start with two
copies of the method's example request. Each request in the batch has its own
fields and lookups. For an asset batch, pick a path for each request. Each call
gets its own response, and one failure does not discard the others. Write
methods cannot be batched.

## Writing to stores

Writes change real stores. Inspector asks you to confirm each one and never
retries it automatically.

If a write fails:

- A final error means nothing changed.
- After a retryable error or a lost response, the change may or may not have
  been applied. Inspector tells you whether to resend the identical request or
  review the current state first.
- If the backend connection closed, restart Inspector.

The [failure and recovery rules](../../specification/spec/protocol.md#failures-and-recovery)
define which errors are retryable.

In the request view, **Not sent** means Inspector refused the request locally.
**Unknown** means Inspector couldn't capture what was sent.

## Allow file downloads

Backends can return files as download URLs. Inspector loads a URL only from a
location you trust:

- `--download-origin https://raw.githubusercontent.com` trusts an HTTPS origin.
- `--download-root /srv/crafts` trusts file URLs under a local directory.

Repeat either option to add more. Nothing is trusted by default. The same rule
covers URL previews, binary files loaded for `crafts/update`, and live examples.

Downloads reject redirects, symlinks, hard links, special files and untrusted
locations. They send no credentials or cookies, bypass proxy settings, enforce
the declared byte count, and are not cached.

Inspector checks each media preview against the pinned manifest. It never
embeds HTML, SVG or unknown media types. The rest of the response is backend
data that Inspector does not verify.

## Development

To run the Inspector's Python and JavaScript tests, including editor bundle and
license checks, run this from the repository root:

```sh title="Terminal"
make test-inspector
```

To rebuild the local editor:

```sh title="Terminal"
npm ci --prefix tools/inspector
npm run --prefix tools/inspector build
```

To set up and compare screenshots, see [the visual-test guide](tests/visual/README.md).
